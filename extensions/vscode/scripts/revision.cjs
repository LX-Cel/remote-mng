"use strict";

// Only packaged editors need source provenance. The development build also runs outside Git.
const fs = require("node:fs");
const path = require("node:path");
const {execFileSync} = require("node:child_process");
const root = path.resolve(__dirname, "..");
const {dashboard, vendor, license, helpers} = require("./terminal-files.cjs");
const shared = [license, ...vendor, ...helpers].map(name => path.relative(root, path.join(dashboard, name)));
const git = (...args) => execFileSync("git", args, {cwd:root, encoding:"utf8", windowsHide:true}).trim();
const revision = git("rev-parse", "--verify", "HEAD");
if (!/^[0-9a-f]{40}$/.test(revision) || git("status", "--porcelain=v1", "--untracked-files=all", "--",
    "src", "media", "scripts", "package.json", "package-lock.json", "tsconfig.json", ".vscodeignore",
    "README.md", "LICENSE", ...shared)) {
  throw new Error("请从已提交的扩展源码打包，以便核对与核心程序的版本。");
}
fs.writeFileSync(path.join(root,"dist","rmg-build.json"), JSON.stringify({apiVersion:1, revision})+"\n");
