"""Deletion preserves evidence while preventing historical alias reuse on the wire."""
# ruff: noqa: F811 -- pytest resolves the imported simulator fixture by name.
import json

import pytest
import pytest_asyncio

from remote_mng.core import Manager, Session
from remote_mng.errors import RemoteError
from remote_mng.redact import Redactor


@pytest_asyncio.fixture
async def manager(tmp_path):
    value = Manager(tmp_path / 'state')
    value.config.put('lab', {'host': 'old.invalid'})
    yield value
    if not value.closing:
        await value.close()


def revision(manager):
    return manager.config._revision(manager.config.read())


async def delete(manager, **kwargs):
    return await manager.console.call('target.delete', {
        'name': 'lab', 'expected_revision': revision(manager), **kwargs})


def history(manager):
    manager.store.put({'id': 'old-job', 'kind': 'job_reference', 'target': 'lab', 'job_id': 'remote-job', 'state': 'succeeded'})
    manager.store.put({'id': 'old-session', 'kind': 'session', 'target': 'lab', 'state': 'disconnected'})
    manager.store.append('old-session', 'retained output')
    manager.taskbook.create('old-task', 'old task', 'lab', plan=[{'method': 'target.check'}])


async def test_history_does_not_block_delete_and_same_alias_does_not_rebind(manager, monkeypatch):
    history(manager)
    old_generation = manager.lifecycle.current('lab')
    before = manager.config.path.read_bytes()
    preview = await delete(manager)
    assert preview['can_delete'] and preview['history_counts'] == {
        'sessions': 1, 'jobs': 1, 'tasks': 1, 'operations': 0, 'tests': 0}
    assert manager.config.path.read_bytes() == before
    assert not preview['blockers'] and not preview['closeable_sessions']
    await delete(manager, dry_run=False, plan_id=preview['plan_id'])
    assert manager.config.read()['targets'] == {}
    assert manager.store.read('old-session')['data'] == 'retained output'
    assert (await manager.taskbook.get('old-task'))['title'] == 'old task'
    manager.config.put('lab', {'host': 'old.invalid'})  # even same host is a new device registration
    assert manager.lifecycle.current('lab') != old_generation
    assert manager.store.get('old-job')['target_generation'] == old_generation
    calls = []
    def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError('Old resource reached a transport')
    monkeypatch.setattr(manager, 'jobs', forbidden)
    for operation in [lambda: manager.job_status('lab', 'remote-job'),
                      lambda: manager.job_logs('lab', 'remote-job'),
                      lambda: manager.job_cancel('lab', 'remote-job'),
                      lambda: manager.job_cleanup('lab', ['remote-job']),
                      lambda: manager.taskbook.get('old-task', refresh=True),
                      lambda: manager.taskbook.invoke('old-task', 'exec.start', {'command': 'wrong-host'}, 'new-step'),
                      lambda: manager.taskbook.cancel('old-task')]:
        with pytest.raises(RemoteError) as rejected:
            await operation()
        assert rejected.value.code == 'target_binding_changed'
    assert calls == []


@pytest.mark.parametrize('kind,state', [('job_reference', 'running'), ('job_reference', 'unknown'),
                                      ('exec', 'running'), ('transfer', 'pending')])
async def test_live_or_uncertain_work_is_actionably_blocked(manager, kind, state):
    manager.store.put({'id': 'active', 'kind': kind, 'target': 'lab', 'job_id': 'job', 'state': state})
    plan = await delete(manager)
    assert not plan['can_delete']
    assert any(b['id'] == 'active' and b['view'] == 'tasks' and b['message'] for b in plan['blockers'])
    with pytest.raises(RemoteError) as denied:
        await delete(manager, dry_run=False, plan_id=plan['plan_id'])
    assert denied.value.code == 'target_in_use'
    assert manager.config.target('lab')['host'] == 'old.invalid'


async def test_definitely_rejected_submission_is_history(manager):
    manager.store.put({'id': 'auth-failure', 'kind': 'job_reference', 'target': 'lab', 'job_id': 'never-started',
                       'state': 'unknown', 'error': {'code': 'credential_missing'}})
    assert (await delete(manager))['can_delete']
    await delete(manager, dry_run=False)


async def test_activity_added_after_preview_invalidates_plan(manager):
    plan = await delete(manager)
    manager.store.put({'id': 'new-job', 'kind': 'job_reference', 'target': 'lab', 'job_id': 'remote', 'state': 'running'})
    with pytest.raises(RemoteError) as changed:
        await delete(manager, dry_run=False, plan_id=plan['plan_id'])
    assert changed.value.code == 'target_delete_plan_changed'


async def test_blocker_links_to_owning_task_and_remote_job(manager):
    manager.taskbook.create('owner-task', 'owner', 'lab')
    manager.taskbook._save_step('owner-task', {'id': 'submitted', 'method': 'job.start', 'state': 'unknown',
        'resource': {'kind': 'job', 'target': 'lab', 'job_id': 'remote-job', 'operation_id': 'job-op'}})
    manager.store.put({'id': 'job-op', 'kind': 'job_reference', 'target': 'lab', 'job_id': 'remote-job', 'state': 'unknown'})
    plan = await delete(manager)
    blocker = next(value for value in plan['blockers'] if value['kind'] == 'job_reference')
    assert blocker['task_id'] == 'owner-task'
    assert blocker['job_id'] == 'remote-job' and blocker['operation_id'] == 'job-op'


async def test_other_target_connecting_does_not_block_this_device(manager):
    manager.opening = 1
    manager.opening_targets['other'] = 1
    assert (await delete(manager))['can_delete']
    await delete(manager, dry_run=False)
    manager.opening = 0
    manager.opening_targets.clear()


class Terminal:
    def __init__(self):
        self.closed = False
    async def close(self):
        self.closed = True


def session(manager, id='live'):
    terminal = Terminal()
    current = Session(id, terminal, Redactor([]))
    manager.sessions[id] = current
    manager.store.put({'id': id, 'kind': 'session', 'target': 'lab', 'state': 'open'})
    return current, terminal


async def test_reviewed_session_closes_only_with_explicit_choice(manager):
    current, terminal = session(manager)
    current.token = None  # an expired/abandoned UI lease must not strand deletion
    plan = await delete(manager)
    assert plan['can_delete'] and plan['closeable_sessions'][0]['id'] == current.id
    with pytest.raises(RemoteError):
        await delete(manager, dry_run=False, plan_id=plan['plan_id'])
    assert not terminal.closed
    removed = await delete(manager, dry_run=False, plan_id=plan['plan_id'], close_sessions=True)
    assert removed['closed_sessions'] == ['live'] and terminal.closed
    assert manager.store.get('live')['state'] == 'closed'


async def test_new_session_is_not_closed_by_old_review(manager):
    _, first = session(manager)
    plan = await delete(manager)
    _, second = session(manager, 'new-live')
    with pytest.raises(RemoteError) as stale:
        await delete(manager, dry_run=False, plan_id=plan['plan_id'], close_sessions=True)
    assert stale.value.code == 'target_delete_plan_changed'
    assert not first.closed and not second.closed


async def test_generation_survives_restart_and_config_restore(manager):
    history(manager)
    generation = manager.lifecycle.current('lab')
    exported = manager.config.read()
    manager.config.remove('lab')  # direct CLI/config path follows same lifecycle
    manager.config.put('lab', {'host': 'new.invalid'})
    admin = manager.console.administration
    await admin.call('config.import', {'config': exported, 'expected_revision': revision(manager), 'dry_run': False})
    assert manager.lifecycle.current('lab') != generation
    root = manager.config.home
    await manager.close()
    replacement = Manager(root)
    try:
        with pytest.raises(RemoteError) as bound:
            await replacement.job_status('lab', 'remote-job')
        assert bound.value.code == 'target_binding_changed'
    finally:
        await replacement.close()
    # fixture cleanup is harmless after an explicit close.


async def test_legacy_records_migrate_before_deletion_is_enabled(tmp_path):
    from remote_mng.config import Config
    from remote_mng.store import Store
    root = tmp_path / 'legacy'
    config = Config(root)
    config.put('lab', {'host': 'old.invalid'})
    store = Store(root)
    store.put({'id': 'legacy-job', 'kind': 'job_reference', 'target': 'lab', 'job_id': 'old', 'state': 'succeeded'})
    store.close()
    manager = Manager(root)
    try:
        generation = manager.lifecycle.current('lab')
        assert manager.store.get('legacy-job')['target_generation'] == generation
        manager.config.remove('lab')
        manager.config.put('lab', {'host': 'new.invalid'})
        with pytest.raises(RemoteError) as bound:
            await manager.job_cancel('lab', 'old')
        assert bound.value.code == 'target_binding_changed'
        assert json.loads((root / 'device-lifecycle.json').read_text())['min_version'] == '0.10.0'
    finally:
        await manager.close()


async def test_identity_edit_with_history_rotates_binding_but_password_repair_does_not(manager):
    history(manager)
    first = manager.lifecycle.current('lab')
    manager.config.put('lab', {'host': 'old.invalid', 'password_env': 'REPAIRED_PASSWORD'})
    assert manager.lifecycle.current('lab') == first
    manager.config.put('lab', {'host': 'new.invalid'})
    assert manager.lifecycle.current('lab') != first
    with pytest.raises(RemoteError):
        manager.lifecycle.require_job('lab', 'remote-job')


async def test_existing_route_fingerprint_preserves_device_generation_on_restart(manager):
    manager.config.put('lab', {
        'protocol': 'telnet', 'host': 'old.invalid', 'username': 'operator',
        'login_steps': [{'expect': 'Password:', 'send_env': 'RMG_OLD_PASSWORD'}, {'expect': 'ready>'}],
        'transfer': {'host': 'files.invalid', 'username': 'upload', 'port': 2222},
    })
    generation = manager.lifecycle.current('lab')
    # The v0.26.7 digest is persisted in the registry and must survive upgrades.
    stored_identity = 'f154865a818a178d00003e6a5e1ca32c63ff5b9a8b8deee5220d82f818af7778'
    row = manager.store.db.execute(
        'SELECT identity FROM target_generations WHERE generation=?', (generation,),
    ).fetchone()
    assert row == (stored_identity,)

    root = manager.config.home
    await manager.close()
    replacement = Manager(root)
    try:
        assert replacement.lifecycle.current('lab') == generation
    finally:
        await replacement.close()


async def test_each_device_edit_checks_the_testing_guard_once(manager, monkeypatch):
    calls = []
    original = manager.testing.guard_mutation

    def check(*args):
        calls.append(args)
        original(*args)

    monkeypatch.setattr(manager.testing, "guard_mutation", check)
    expected = revision(manager)
    before = manager.config.target("lab")
    after = {**before, "username": "operator"}
    manager.config.patch("lab", {"username": "operator"}, expected, dry_run=True)
    assert calls == [("lab", before, after)]
    calls.clear()

    await manager.console.call("target.save", {
        "name": "lab", "mode": "replace", "config": after, "expected_revision": expected, "dry_run": True,
    })
    assert calls == [("lab", before, after)]
    assert revision(manager) == expected


async def test_registry_failure_stops_new_resource_routing(manager, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError('simulated registry failure')
    monkeypatch.setattr(manager.lifecycle, '_register', fail)
    with pytest.raises(OSError):
        manager.config.put('lab', {'host': 'changed.invalid'})
    with pytest.raises(RemoteError) as stopped:
        manager.lifecycle.current('lab')
    assert stopped.value.code == 'target_registry_unavailable'

# Reuse the in-process frontend simulator; no real SSH/Telnet endpoint is used.
from test_testing_engine import lab, wait_state  # noqa: E402,F401


async def test_delete_prunes_test_bindings_but_preserves_shared_definitions(lab):
    manager, _ = lab
    admin = manager.console.administration
    plan = await admin.call('target.delete', {'name': 'board', 'expected_revision': revision(manager)})
    assert plan['testing_effects']['device_binding']
    assert plan['testing_effects']['definitions'] == [
        {'name': 'smoke', 'action': 'retain_other_targets', 'remaining_targets': ['alias']}]
    await admin.call('target.delete', {'name': 'board', 'expected_revision': revision(manager),
                                      'dry_run': False, 'plan_id': plan['plan_id']})
    testing = manager.config.read()['testing']
    assert set(testing['devices']) == {'alias'}
    assert testing['definitions']['smoke']['allowed_targets'] == ['alias']
    manager.config.remove('alias')
    assert manager.config.read()['testing']['definitions'] == {}
    assert manager.config.read()['profiles']['ctp']


async def test_queued_and_running_tests_block_delete_with_actionable_link(lab):
    manager, _ = lab
    manager.testing.pause('board')
    run = manager.testing.submit('board', 'smoke', {}, 'queued')
    plan = await manager.console.call('target.delete', {'name': 'board', 'expected_revision': revision(manager)})
    assert any(b['id'] == run['id'] and b['view'] == 'testing' for b in plan['blockers'])
    with pytest.raises(RemoteError):
        manager.config.remove('board')
    await manager.testing.cancel(run['id'], 'cancel-queued')
    assert manager.testing.get(run['id'])['state'] == 'cancelled'


async def test_unrelated_running_test_does_not_block_pruning_deleted_device(lab):
    manager, _ = lab
    manager.config.put('unrelated', {'host': '127.0.0.2', 'port': 2222})
    configuration = manager.testing.config_get()
    configuration['config']['devices']['unrelated'] = {'profile': 'ctp', 'resources': ['unrelated-board']}
    configuration['config']['definitions']['smoke']['allowed_targets'].append('unrelated')
    manager.testing.configure(configuration['config'], configuration['revision'], dry_run=False)
    run = manager.testing.submit('board', 'smoke', {'delay': .15}, 'unrelated-deletion')
    await wait_state(manager, run['id'], {'running'})
    preview = await manager.console.call('target.delete', {'name': 'unrelated', 'expected_revision': revision(manager)})
    assert preview['can_delete'] and not preview['blockers']
    await manager.console.call('target.delete', {'name': 'unrelated', 'expected_revision': revision(manager),
                                                'plan_id': preview['plan_id'], 'dry_run': False})
    assert 'unrelated' not in manager.config.read()['testing']['devices']
    assert (await wait_state(manager, run['id'], {'completed'}))['verdict'] == 'pass'


async def test_auth_repair_keeps_queued_test_snapshot_and_active_frontend(lab, monkeypatch):
    manager, terminals = lab
    manager.testing.pause('board')
    first = manager.testing.submit('board', 'smoke', {'delay': .1}, 'before-repair')
    generation = manager.lifecycle.current('board')
    monkeypatch.setenv('RMG_TEST_PASSWORD', 'simulated-password')
    cfg = manager.config.target('board')
    manager.config.put('board', {**cfg, 'password_env': 'RMG_TEST_PASSWORD'})
    assert manager.lifecycle.current('board') == generation
    with pytest.raises(RemoteError) as route_change:
        manager.config.put('board', {**cfg, 'host': '127.0.0.2'})
    assert route_change.value.code == 'test_configuration_busy'
    manager.testing.resume('board')
    await wait_state(manager, first['id'], {'running'})
    monkeypatch.setenv('RMG_TEST_PASSWORD_2', 'replacement-password')
    cfg = manager.config.target('board')
    manager.config.put('board', {**cfg, 'password_env': 'RMG_TEST_PASSWORD_2'})
    second = manager.testing.submit('board', 'smoke', {}, 'after-repair')
    assert (await wait_state(manager, first['id'], {'completed'}))['verdict'] == 'pass'
    assert (await wait_state(manager, second['id'], {'completed'}))['verdict'] == 'pass'
    assert len(terminals) == 1


@pytest.mark.parametrize('kind', ['exec', 'transfer', 'session_step', 'session_exec', 'console_file_request'])
async def test_unknown_ordinary_history_has_one_explicit_detach_path(manager, kind):
    manager.store.put({'id': 'unknown-op', 'kind': kind, 'target': 'lab', 'state': 'unknown',
                       'reason': 'local_manager_restarted'})
    manager.store.append('unknown-op', 'incomplete evidence')
    plan = await delete(manager)
    assert plan['can_delete'] and not plan['blockers']
    assert plan['unknown_records'][0]['id'] == 'unknown-op'
    with pytest.raises(RemoteError) as no_confirmation:
        await delete(manager, dry_run=False, plan_id=plan['plan_id'])
    assert no_confirmation.value.code == 'target_delete_confirmation_required'
    with pytest.raises(RemoteError) as cli_bypass:
        manager.config.remove('lab')
    assert cli_bypass.value.code == 'target_delete_confirmation_required'
    await delete(manager, dry_run=False, plan_id=plan['plan_id'], acknowledge_unknown=True)
    assert manager.store.get('unknown-op')['state'] == 'unknown'
    assert manager.store.read('unknown-op')['data'] == 'incomplete evidence'
    assert manager.config.read()['targets'] == {}


async def test_unknown_task_step_does_not_permanently_strand_deletion(manager):
    manager.taskbook.create('uncertain-task', 'uncertain', 'lab')
    manager.taskbook._save_step('uncertain-task', {'id': 'step', 'method': 'exec.start', 'state': 'unknown'})
    plan = await delete(manager)
    assert plan['can_delete']
    assert any(x['kind'] == 'task' and x['id'] == 'uncertain-task' for x in plan['warnings'])
    await delete(manager, dry_run=False, plan_id=plan['plan_id'], acknowledge_unknown=True)
    assert (await manager.taskbook.get('uncertain-task'))['state'] == 'needs_attention'
