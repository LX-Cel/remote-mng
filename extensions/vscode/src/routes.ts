import {Doc, Failure} from "./model";
import {extensionReport} from "./contributions";
import {Scope} from "./scope";
import {addTarget, device, editTarget, inspection, monitor, renameTarget, deviceCommand} from "./devices";
import {helper, jobs} from "./jobs";
import {test, testLibrary, testReport} from "./testing";
import {task, taskLibrary} from "./workflows";
import {createTask} from "./author";
import {history, operation, taskBook, trackedTask} from "./operations";
import {agents, agentReport, consult} from "./agents";
import {integrations, maintenance} from "./maintenance";
import {manage} from "./settings";

export async function route(s: Scope, name: string, data: Doc): Promise<void> {
    s.active();
    switch (name) {
        case "device": return device(s,data);
        case "extensionReport": return extensionReport(s,data);
        case "addTarget": return data.proposal ? editTarget(s,undefined,data.proposal) : addTarget(s);
        case "renameTarget": {
            const target = await s.checked(data,"重命名设备");
            if (target) await renameTarget(s,target);
            return;
        }
        case "deviceMaintenance": return deviceCommand(s,data);
        case "helper": return helper(s,data);
        case "jobs": return jobs(s,data);
        case "monitor": return monitor(s,data);
        case "inspection": return inspection(s,data);
        case "test": return test(s,data);
        case "testLibrary": return testLibrary(s);
        case "testReport": return testReport(s,data);
        case "task": return task(s,data);
        case "taskLibrary": return taskLibrary(s);
        case "createTask": return createTask(s);
        case "history": return history(s,data);
        case "operation": return operation(s,data);
        case "taskBook": return taskBook(s);
        case "trackedTask": return trackedTask(s,data);
        case "manage": return manage(s);
        case "agents": return agents(s);
        case "agentReport": return agentReport(s,data);
        case "consult": return consult(s,data);
        case "integrations": return integrations(s);
        case "maintenance": return maintenance(s);
        default: throw new Failure("unknown_command","无法识别这条操作，请刷新原视图。");
    }
}
