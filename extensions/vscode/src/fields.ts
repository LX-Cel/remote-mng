import {Doc, Failure, str} from "./model";
import {escape} from "./visual";

export interface Field {
    name: string; label: string; initial?: unknown; help?: string; required?: boolean; wide?: boolean;
    hint?: string; options?: [string,string][]; lines?: number; when?: [string,string];
    type?: "number"|"text"|"checkbox"; decimal?: boolean; min?: number; max?: number; locked?: boolean;
}
export interface Group { title: string; fields: Field[]; advanced?: boolean }
export type Values = Record<string,string>;
const attr = (value: unknown) => str(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;")
    .replaceAll('"',"&quot;").replaceAll("'","&#39;").replace(/\n/g,"&#10;");

export function control(f: Field): string {
    const common = ' id="' + attr(f.name) + '" name="' + attr(f.name) + '" ' +
        (f.locked ? f.options ? "disabled " : "readonly " : "") + (f.required ? "required " : "") + 'placeholder="' + attr(f.hint) + '"' +
        (f.help ? ' aria-describedby="' + attr(f.name) + '-help"' : "");
    const value = str(f.initial);
    let input: string;
    if (f.type === "checkbox") return '<div class="field full"><label class="check-option"><input type="checkbox"' +
        common + ' value="yes"' + (value === "yes" ? ' checked' : '') + '>' + escape(f.label) + '</label>' +
        (f.help ? '<small id="' + attr(f.name) + '-help">' + escape(f.help) + '</small>' : "") + '</div>';
    if (f.options) input = '<select' + common + '>' + f.options.map(([v,title]) =>
        '<option value="' + attr(v) + '"' + (v === value ? " selected" : "") + '>' + escape(title) + '</option>').join("") + '</select>';
    else if (f.lines) input = '<textarea rows="' + f.lines + '" maxlength="131072" spellcheck="false"' +
        common + '>' + attr(value) + '</textarea>';
    else input = '<input type="' + (f.type || "text") + '" value="' + attr(value) + '" maxlength="4096"' +
        (f.decimal ? ' step="any"' : "") + (f.min !== undefined ? ' min="' + f.min + '"' : "") + (f.max !== undefined ? ' max="' + f.max + '"' : "") + common + '>';
    return '<div class="field' + (f.wide || f.lines ? " full" : "") + '"' +
        (f.when ? ' data-when="' + attr(f.when[0]) + '" data-is="' + attr(f.when[1]) + '"' : "") +
        '><label for="' + attr(f.name) + '">' + escape(f.label) + (f.required ? ' <span aria-hidden="true">*</span>' : "") +
        '</label>' + input + (f.help ? '<small id="' + attr(f.name) + '-help">' + escape(f.help) + '</small>' : "") + '</div>';
}

export function validateFields(list: Field[], input: Doc): Values {
    const result: Values = Object.create(null);
    for (const f of list) {
        if (f.when && result[f.when[0]] !== f.when[1]) { result[f.name] = ""; continue; }
        const field = f.locked ? str(f.initial) : input[f.name] ?? "";
        const number = Number(field);
        if (typeof field !== "string" || field.length > (f.lines ? 131072 : 4096) || field.includes("\0") ||
            (f.type === "checkbox" && field !== "" && field !== "yes") || (f.required && !field.trim()) || (f.options && !f.options.some(([v]) => v === field)) ||
            (f.type === "number" && field && (!Number.isFinite(number) || (!f.decimal && !Number.isInteger(number)) ||
                (f.min !== undefined && number < f.min) || (f.max !== undefined && number > f.max)))) {
            throw new Failure("invalid_field","请核对「" + f.label + "」。",{field:f.name});
        }
        result[f.name] = field;
    }
    return result;
}

export function inputs(groups: Group[]): string {
    return groups.map(group => {
        const fields = '<div class="fields">' + group.fields.map(control).join("") + '</div>';
        return group.advanced ? '<details><summary>' + escape(group.title) + '</summary>' + fields + '</details>' :
            '<section><h2>' + escape(group.title) + '</h2>' + fields + '</section>';
    }).join("");
}
