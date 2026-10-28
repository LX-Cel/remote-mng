"""Exercise direct Telnet and device removal against an isolated shipped manager."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import time

import aiohttp
import asyncssh
import telnetlib3

from remote_mng.runtime import command_prefix
from smoke_device_usability_release import PrivateManager, require


class NoAuthentication(asyncssh.SSHServer):
    def begin_auth(self, username):
        return False


class DirectTerminal:
    def __init__(self):
        self.tasks, self.inputs = set(), []

    async def start(self):
        self.server = await telnetlib3.create_server('127.0.0.1', 0, shell=self.shell,
            encoding='utf-8', connect_maxwait=.1)
        self.config = {'protocol': 'telnet', 'host': '127.0.0.1',
            'port': self.server.sockets[0].getsockname()[1], 'connect_timeout': 5,
            'shell': 'unknown', 'login_steps': []}

    async def shell(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        try:
            writer.write('root@loopback:~# ')
            await writer.drain()
            while data := await reader.read(1024):
                self.inputs.append(data)
        finally:
            writer.close()
            self.tasks.discard(task)

    async def close(self):
        self.server.close()
        await self.server.wait_closed()
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def eventually(predicate, message):
    for _ in range(100):
        if predicate():
            return
        await asyncio.sleep(.05)
    raise AssertionError(message)


async def smoke(options):
    started = time.monotonic()
    prefix = [str(options.binary.resolve())] if options.binary else command_prefix()
    result = {'state': 'failed', 'checks': [], 'real_targets': False}
    if options.binary:
        result['tested_binary_sha256'] = hashlib.sha256(options.binary.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory(prefix='rmg direct cleanup ') as temporary:
        base = Path(temporary).resolve()
        manager = PrivateManager(base, prefix, bool(options.binary))
        terminal, ssh = DirectTerminal(), None
        phase = 'start_loopback'
        try:
            await terminal.start()
            remote = base / 'remote-files'
            remote.mkdir()
            key = asyncssh.generate_private_key('ssh-ed25519')
            ssh = await asyncssh.create_server(NoAuthentication, '127.0.0.1', 0,
                server_host_keys=[key], sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=str(remote)))
            hosts = base / 'hosts'
            hosts.write_text(f'[127.0.0.1]:{ssh.get_port()} {key.export_public_key().decode()}', encoding='utf-8')
            await manager.start()
            runtime = await manager.run_binary('runtime-info')
            require(not options.binary or runtime['frozen'], 'Expected a frozen runtime')
            require(not options.expected_version or runtime['version'] == options.expected_version, 'Unexpected runtime version')
            result.update(version=runtime['version'], frozen=runtime['frozen'])
            transfer = {'host': '127.0.0.1', 'port': ssh.get_port(), 'username': 'files',
                        'known_hosts': str(hosts), 'client_keys': [], 'ssh_config': []}
            cfg = {**terminal.config, 'transfer': transfer}
            saved = await manager.admin('target.save', {'name': 'direct', 'config': cfg, 'mode': 'create',
                'expected_revision': (await manager.admin())['revision'], 'dry_run': False, 'remember_password': False})
            require(not saved['config'].get('username') and not saved['config'].get('password_ref'), 'Direct target unexpectedly acquired authentication')
            require((await manager.run_binary('target', 'check', 'direct'))['connected'], 'Direct Telnet check failed')
            opened = await manager.rpc('session.open', {'target': 'direct'})
            await eventually(lambda: bool(terminal.tasks), 'Direct Telnet session is not active')
            for _ in range(100):
                log = await manager.rpc('session.read', {'id': opened['id'], 'offset': 0})
                if 'root@loopback:~#' in log['data']:
                    break
                await asyncio.sleep(.05)
            require('root@loopback:~#' in log['data'], 'Direct root prompt did not reach the terminal')
            require(not terminal.inputs, 'Manager sent unsolicited login text or shell commands')
            result['checks'].append('telnet_direct_root_prompt_without_username_password_or_unsolicited_input')

            async def request(path, *, data=None, body=None):
                async with manager.http.post(manager.origin + '/ui/api/files/' + path,
                        **({'data': data} if data is not None else {'json': body or {}})) as response:
                    payload = await response.json()
                    require(response.status == 200 and payload.get('ok'), 'Files API failed')
                    return payload['result']

            async def stage(name, content):
                form = aiohttp.FormData(quote_fields=False)
                form.add_field('file', content, filename=name, content_type='application/octet-stream')
                return await request('uploads', data=form)

            phase = 'independent_sftp_staging'
            uploaded = await stage('package.bin', b'isolated uploaded package')
            unattached = await stage('unsubmitted.bin', b'unassigned local selection')
            params = {'request_id': 'direct-file-request', 'target': 'direct', 'direction': 'upload',
                'remote_path': '/package.bin', 'upload_id': uploaded['upload_id'],
                'expected_revision': (await manager.admin())['revision']}
            submitted = await request('transfers', body=params)
            for _ in range(100):
                operation = await manager.rpc('operation.get', {'id': submitted['operation_id']})
                if operation['state'] != 'running':
                    break
                await asyncio.sleep(.05)
            require(operation['state'] == 'succeeded', 'Independent SFTP transfer failed')
            require((remote / 'package.bin').read_bytes() == b'isolated uploaded package', 'Uploaded package missing')
            result['checks'].append('direct_telnet_keeps_independent_ssh_file_channel')

            phase = 'review_and_remove'
            revision = (await manager.admin())['revision']
            plan = await manager.admin('target.delete', {'name': 'direct', 'dry_run': True, 'expected_revision': revision})
            require(plan['can_delete'] and len(plan['closeable_sessions']) == 1, 'Delete plan did not identify the sole terminal')
            removed = await manager.admin('target.delete', {'name': 'direct', 'dry_run': False,
                'expected_revision': revision, 'plan_id': plan['plan_id'], 'close_sessions': True})
            require(removed['removed'] and removed['cleanup']['local_complete'], 'Removal did not confirm local cleanup')
            await eventually(lambda: not terminal.tasks, 'Remote simulator still has an owned Telnet connection')
            require(not terminal.inputs, 'Deletion injected commands into the root terminal')
            require(not (manager.home / 'console-files' / (uploaded['upload_id'] + '.bin')).exists(), 'Device upload cache remains')
            require((manager.home / 'console-files' / (unattached['upload_id'] + '.bin')).is_file(), 'Unassigned file selection was deleted')
            require((remote / 'package.bin').is_file(), 'Removing connection deleted a remote business file')
            require(not (await manager.admin())['targets'], 'Removed device remains configured')
            history = await manager.rpc('session.read', {'id': opened['id'], 'offset': 0})
            require('root@loopback:~#' in history['data'], 'Necessary session history was removed')
            repeated = await request('transfers', body=params)
            require(repeated['operation_id'] == submitted['operation_id'], 'Deletion broke file-request deduplication')
            result['checks'].append('delete_closes_telnet_and_clears_exclusive_cache_while_preserving_history_and_remote_files')
            result['checks'].append('unassigned_staging_and_file_request_deduplication_are_preserved')
            result['state'] = 'passed'
        except Exception as error:
            result['error'] = {'phase': phase, 'type': type(error).__name__,
                'message': str(error) if isinstance(error, AssertionError) else 'Smoke failed; private output withheld'}
        finally:
            await manager.stop()
            await terminal.close()
            if ssh:
                ssh.close()
                await ssh.wait_closed()
    result['elapsed_seconds'] = round(time.monotonic() - started, 2)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', type=Path)
    parser.add_argument('--expected-version')
    parser.add_argument('--output', type=Path, required=True)
    options = parser.parse_args()
    report = asyncio.run(smoke(options))
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report))
    raise SystemExit(0 if report['state'] == 'passed' else 1)
