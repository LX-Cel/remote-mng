'use strict';
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');

const {dashboard, vendor, license:licenseFile, helpers} = require('./terminal-files.cjs');
const output = path.resolve(__dirname, '../dist/terminal');
fs.mkdirSync(output, {recursive:true});
const license = fs.readFileSync(path.join(dashboard, licenseFile), 'utf8');
for (const name of vendor) {
  const bytes = fs.readFileSync(path.join(dashboard, name));
  const digest = createHash('sha256').update(bytes).digest('hex');
  if (!license.split(/\r?\n/).includes(digest + '  ' + name)) {
    throw new Error('复核终端资源和本地补丁后再构建 ' + name);
  }
  fs.writeFileSync(path.join(output, name), bytes);
}
fs.writeFileSync(path.join(output, licenseFile), license);
for (const name of helpers) fs.copyFileSync(path.join(dashboard,name), path.join(output,name));
