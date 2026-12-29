// Both copying and Git provenance must use the same shared terminal sources.
"use strict";

const path = require("node:path");
const dashboard = path.resolve(__dirname, "../../../src/remote_mng/assets/dashboard");
const vendor = ["xterm.js", "xterm-fit.js", "xterm.css"];
const license = "xterm-LICENSE";
const helpers = ["terminal-text.js"];
module.exports = {dashboard, vendor, license, helpers};
