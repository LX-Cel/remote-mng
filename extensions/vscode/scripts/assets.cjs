'use strict';
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');

const dashboard = path.resolve(__dirname, '../../../src/remote_mng/assets/dashboard');
const output = path.resolve(__dirname, '../dist/terminal');
fs.mkdirSync(output, {recursive:true});
const license = fs.readFileSync(path.join(dashboard, 'xterm-LICENSE'), 'utf8');
for (const name of ['xterm.js','xterm-fit.js','xterm.css']) {
  const bytes = fs.readFileSync(path.join(dashboard, name));
  const digest = createHash('sha256').update(bytes).digest('hex');
  if (!license.split(/\r?\n/).includes(digest + '  ' + name)) {
    throw new Error('复核终端资源和本地补丁后再构建 ' + name);
  }
  fs.writeFileSync(path.join(output, name), bytes);
}
fs.writeFileSync(path.join(output, 'xterm-LICENSE'), license);
fs.copyFileSync(path.join(dashboard,'terminal-text.js'), path.join(output,'terminal-text.js'));
