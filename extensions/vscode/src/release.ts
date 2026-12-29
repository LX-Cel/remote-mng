/** Keep executable code identical across distributions. Only the reviewed package manifest varies. */
const product = require("../package.json") as {
    name: string; publisher: string; displayName: string;
    rmgRelease?: {namespace: string; stamp: string};
};
const release = product.rmgRelease;
export const installName = product.name;
export const extensionId = product.publisher + "." + installName;
export const namespace = release?.namespace ?? "remoteMng";
export const prefix = namespace + ".";
export const title = release ? product.displayName : "remote-mng";

if (release ? (!/^remote-mng-[a-z][a-z0-9-]{0,47}$/.test(installName) ||
    namespace !== "remoteMng_" + installName.slice("remote-mng-".length).replaceAll("-","_") ||
    !/^[a-f0-9]{64}$/.test(release.stamp)) : installName !== "remote-mng") {
    throw new Error("无法核对扩展的发行标识。");
}

export function matchesRelease(record: Record<string,unknown>): boolean {
    return record.distribution_stamp === release?.stamp;
}
