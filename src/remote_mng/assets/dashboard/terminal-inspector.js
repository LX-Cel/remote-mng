"use strict";

window.rmgTerminalInspector = function (ctx) {
  const {$, el, button, input, check, options, status, duration, clock, loadPreference, save, privateText} = window.rmgTerminalKit;
  const {current, direct, flash, copyText, call} = ctx;
  const panel = $("term-inspector"), title = el("div",null,"term-head"), body = el("div",null,"term-inspector-body");
  let mode, id, revision = 0, controller, refreshTimer, refreshLive, trigger, chosenBlock;
  let marks = [], blockItems = [], oldest, blockRead, pageRun, requestedBlock, markVersion = 0;
  const matrix = new Map(), selected = new Set(), rowStates = new Map();
  const pages = {blocks:"命令块",output:"输出",timeline:"时间线"};
  const tabs = el("div",null,"term-switch");
  const chip = new Map();
  for (const [key,name] of Object.entries(pages)) {
    const item = button(name,() => { if (mode !== key || chosenBlock) open(key); });
    chip.set(key,item);
    tabs.append(item);
  }
  title.append(tabs,button("关闭终端记录",() => close(),"close"));
  panel.append(title,body);
  // On short and touch-sized screens a side pane can leave less than a
  // single row for results. Reuse the same DOM and search cursor in a
  // top-layer sheet. The covered terminal cannot receive stray keystrokes.
  const compact = matchMedia("(max-width:760px), (max-height:520px)");
  const sheet = el("dialog",null,"term-inspector-sheet");
  sheet.setAttribute("aria-label","终端记录");
  panel.after(sheet);
  function place() {
    const active = document.activeElement;
    const restore = panel.contains(active);
    if (!panel.hidden && compact.matches) {
      if (sheet.open || document.querySelector("dialog:modal")) return;
      sheet.append(panel,$("term-toast"));
      sheet.showModal();
    } else if (panel.parentElement === sheet) {
      if (sheet.open) sheet.close();
      sheet.before(panel);
      sheet.after($("term-toast"));
    } else return;
    if (restore && !panel.hidden) active.focus({preventScroll:true});
  }
  // A native sheet stays in the top layer when its page is hidden. Release
  // it on committed navigation, including a nested task or evidence dialog.
  document.addEventListener("rmg:before-view-change",({detail}) => {
    if (detail.view === "sessions" && !panel.hidden) close(false);
  });
  document.addEventListener("rmg:select-session",({detail}) => {
    if (sheet.open && detail?.id === id) close(false);
  });
  compact.addEventListener("change",place);
  sheet.addEventListener("cancel", event => { event.preventDefault(); close(); });
  document.addEventListener("close",event => {
    if (event.target !== sheet && !panel.hidden && compact.matches) place();
  },true);
  function message(value,bad = false) {
    const note = el("p",value,bad ? "term-warning" : "small");
    note.setAttribute("role","status");
    return note;
  }
  async function request(action, fields = {}, scope = controller) {
    if (!scope || !id) return null;
    try {
      const result = await call(action,{session_id:id,...fields},scope.signal);
      if (scope.signal.aborted || current().id !== id || result.session_id !== id) return null;
      return result;
    } catch (error) {
      if (!scope.signal.aborted) throw error;
      return null;
    }
  }
  function close(focus = true, switching = false) {
    ++revision;
    ++markVersion;
    clearTimeout(refreshTimer);
    controller?.abort(); pageRun?.abort();
    panel.hidden = true;
    if (!switching) place();
    body.replaceChildren();
    mode = id = controller = chosenBlock = refreshLive = blockRead = requestedBlock = null;
    $("term-search").setAttribute("aria-expanded","false");
    $("term-blocks").setAttribute("aria-expanded","false");
    selected.clear(); matrix.clear(); rowStates.clear();
    blockItems = []; marks = [];
    if (focus) trigger?.focus({preventScroll:true});
    direct.scheduleFit();
  }
  function open(key, block = null, query = "") {
    const state = current();
    if (!state.id || !state.visible) return;
    const wasOpen = !panel.hidden;
    close(false,true);
    ctx.closeFinder(); ctx.closePopup();
    const version = revision;
    mode = key; chosenBlock = block;
    id = state.id;
    controller = new AbortController();
    panel.hidden = false;
    trigger = $(key === "output" ? "term-search" : "term-blocks");
    trigger.setAttribute("aria-expanded","true");
    panel.dataset.mode = key;
    for (const [name,item] of chip) item.setAttribute("aria-pressed",String(name === key));
    place();
    if (!wasOpen) window.rmgMotion?.reveal(panel,"surface");
    if (key === "output") output(block,query,version);
    else if (key === "timeline") timeline(version);
    else blocks();
    if (key !== "output") chip.get(key).focus({preventScroll:true});
  }
  panel.addEventListener("keydown",event => {
    if (event.key === "Escape" && !event.isComposing && !event.defaultPrevented) {
      event.preventDefault(); close();
    }
  });
  function scopeIds(rows) {
    return rows.filter(row => selected.has(row.id)).reverse().map(row => row.id);
  }
  function revealBlock(key) {
    const item = rowStates.get(key)?.node;
    if (!item) return false;
    const target = item.querySelector(".term-block-toggle");
    if (target.getAttribute("aria-expanded") === "false") target.click();
    target.focus({preventScroll:true});
    item.scrollIntoView({block:"nearest"});
    return true;
  }
  function focusBlock(key) {
    if (mode === "blocks" && revealBlock(key)) return;
    open("blocks");
    requestedBlock = key;
  }
  function analyze(ids) {
    if (!ids.length || current().id !== id || !window.rmgAgentRuns) return;
    window.rmgAgentRuns.open({intent:"terminal",label:current().record?.target_display_name || current().record?.target || "终端",
      refs:{session_id:id,ids}});
  }
  function draft(ids,trigger) {
    if (current().id === id && ids.length) window.rmgWorkbench?.preview?.(ids,trigger);
  }
  function markText(row) {
    const included = marks.includes(row.offset);
    row.node.setAttribute("aria-pressed",String(included));
    row.node.title = included ? "移除书签" : "添加书签";
    row.node.setAttribute("aria-label",row.node.title);
  }
  function bookmark(offset,done) {
    const node = button("添加书签",async () => {
      node.disabled = true;
      const version = revision;
      const removing = marks.includes(offset);
      try {
        const page = await request("mark",{offset,remove:removing});
        if (page && version === revision) {
          ++markVersion;
          marks = marks.filter(value => value !== offset);
          if (page.bookmarks.includes(offset)) marks.push(offset);
          markText({node,offset}); done?.();
        }
      } catch (error) { if (version === revision) flash(ctx.errorText(error),true); }
      finally { node.disabled = false; }
    },"mark");
    node.classList.add("term-mark");
    markText({node,offset});
    return node;
  }
  function compare(block,baseline) {
    const session = id;
    const view = window.rmgTerminalKit.modal("对比命令输出","term-diff");
    const box = el("div",null,"term-diff-body");
    box.dataset.sensitive = "";
    box.append(message("正在对比…"));
    view.append(box); view.showModal();
    const before = blockItems.find(item => item.id === baseline);
    const currentItem = blockItems.find(item => item.id === block);
    request("compare",{block,...(baseline ? {baseline} : {})}).then(page => {
      if (!view.open || !page || session !== id) return;
      const first = before || blockItems.find(item => item.id === page.baseline);
      const line = row => row ? [clock(row.started_at),row.command].join("  ") : "上一次成功输出";
      box.replaceChildren(el("code","− " + line(first),"term-remove"),el("code","+ " + line(currentItem),"term-add"));
      if (page.incomplete) box.append(message("仅对比可见片段。存在隐藏内容、截断或日志缺口。",true));
      if (!page.diff.length) box.append(message(page.equal ? "两次输出相同。" : "可见片段中没有差异。"));
      else {
        const text = el("pre");
        for (const value of page.diff) text.append(el("span",value + "\n",
          value.startsWith("+") ? "term-add" : value.startsWith("-") ? "term-remove" : ""));
        box.append(text,button("复制差异",() => copyText(page.diff.join("\n")),"copy",true));
      }
    }).catch(error => { if (view.open) box.replaceChildren(message(ctx.errorText(error),true)); });
  }
  function updateGroup() {
    const group = $("term-block-group");
    if (!group) return;
    const ids = scopeIds(blockItems);
    group.hidden = !ids.length;
    if (group.hidden) return;
    const rows = blockItems.filter(row => selected.has(row.id));
    const actions = [el("span","已选 " + ids.length)];
    if (ids.length === 2 && rows.every(row => row.output_range)) {
      actions.push(button("对比",() => compare(ids[1],ids[0]),"diff",true));
    }
    if (window.rmgAgentRuns && ids.length <= 8) actions.push(button("分析", () => analyze(ids),"agent",true));
    if (window.rmgWorkbench?.preview && rows.every(row => row.state === "succeeded" && !row.command_truncated)) {
      actions.push(button("保存为任务",event => draft(ids,event.currentTarget),"mark",true));
    }
    actions.push(button("取消选择",() => {
      selected.clear();
      for (const field of matrix.values()) field.checked = false;
      updateGroup();
    },"close"));
    group.replaceChildren(...actions);
  }
  function recordView(item) {
    const card = el("article",null,"term-block");
    card.dataset.blockId = item.id;
    card.dataset.sensitive = "";
    const top = el("div",null,"term-block-head");
    const tick = input("选择命令 " + clock(item.started_at),"checkbox");
    tick.checked = selected.has(item.id);
    tick.hidden = item.hidden;
    tick.addEventListener("change", () => {
      if (tick.checked && selected.size >= 48) {
        tick.checked = false; flash("一次最多可选 48 条。"); return;
      }
      if (tick.checked) selected.add(item.id); else selected.delete(item.id);
      updateGroup();
    });
    matrix.set(item.id,tick);
    const tag = el("span",status(item));
    tag.dataset.commandTone = item.state;
    const actor = item.actor?.name || (item.actor?.kind === "console" ? "你" : "终端");
    top.append(tick,el("small",actor),el("time",clock(item.started_at)),tag,el("small",duration(item)));
    const cmd = el("code",item.command || "命令已隐藏");
    const toggle = button(item.hidden ? "敏感命令" : "展开命令输出",() => {
      const expanded = details.hidden;
      details.hidden = !expanded;
      toggle.setAttribute("aria-expanded",String(expanded));
      toggle.title = expanded ? "收起命令输出" : "展开命令输出";
      toggle.setAttribute("aria-label",toggle.title);
      if (expanded && !details.childElementCount) void load();
    },"right");
    toggle.classList.add("term-block-toggle");
    toggle.append(cmd);
    toggle.disabled = item.hidden;
    toggle.setAttribute("aria-expanded","false");
    const details = el("div",null,"term-block-detail");
    details.hidden = true;
    const tools = el("div",null,"term-block-actions");
    const action = (name,fn,glyph,visible = false) => tools.append(button(name,fn,glyph,visible));
    if (!item.hidden) {
      if (item.output_range) {
        action("定位",() => {
          if (!direct.locateCommand(item.id)) { open("output", item); return; }
          if (compact.matches) close(false);
        },"right",true);
      }
      if (!item.command_truncated) {
        action("复制命令",() => copyText(item.command),"copy");
        if (current().record?.state === "open") action("编辑命令",() => {
          const command = item.command;
          if (compact.matches) close(false);
          ctx.editor.open(command,"已放入草稿，核对后再运行。");
        },"edit");
      }
      if (item.output_range) {
        action("对比上次成功输出",() => compare(item.id),"diff");
        if (window.rmgAgentRuns) action("让 Agent 分析",() => analyze([item.id]),"agent");
      }
      if (window.rmgWorkbench?.preview && item.state === "succeeded" && !item.command_truncated) {
        action("保存为常用任务",event => draft([item.id],event.currentTarget),"mark");
      }
    }
    async function load() {
      if (!item.output_range) { details.append(message("尚无完整输出回执，请核对实时终端。")); return; }
      const progress = message("正在读取…");
      details.append(progress);
      try {
        const page = await request("context",{ids:[item.id]});
        if (!page || !card.isConnected) return;
        const selected = page.blocks[0];
        const pre = el("pre",selected.output || "没有可见输出");
        pre.tabIndex = 0;
        const footer = el("div",null,"term-line");
        if (selected.output) footer.append(button("复制输出",() => copyText(selected.output),"copy",true));
        footer.append(button("搜索此条输出",() => open("output",item),"search",true));
        if (selected.workflow_run_id) footer.append(button("查看相关验证",() =>
          window.rmgTerminalGuide({run_id:selected.workflow_run_id}),"guide",true));
        details.replaceChildren(pre);
        if (selected.incomplete) details.append(message("仅显示可核对的片段。",true));
        details.append(footer);
      } catch (error) { progress.textContent = ctx.errorText(error); }
    }
    card.append(top,toggle,details,tools);
    return card;
  }
  function showBlocks() {
    const list = $("term-block-list");
    if (!list || mode !== "blocks") return;
    const bottom = $("term-block-earlier");
    const filter = $("term-block-filter").value.trim().toLowerCase();
    const visible = blockItems.filter(item => !filter || item.command?.toLowerCase().includes(filter));
    const keep = new Set(visible.map(item => item.id));
    for (const [key,entry] of rowStates) {
      if (!keep.has(key)) { entry.node.remove(); rowStates.delete(key); matrix.delete(key); }
    }
    let previous;
    for (const item of visible) {
      const signature = JSON.stringify(item);
      let entry = rowStates.get(item.id);
      if (!entry || signature !== entry.signature) {
        const node = recordView(item);
        if (entry) entry.node.replaceWith(node);
        entry = {node,signature};
        rowStates.set(item.id,entry);
      }
      if (previous ? previous.nextElementSibling !== entry.node : list.firstElementChild !== entry.node) {
        list.insertBefore(entry.node,previous ? previous.nextElementSibling : list.firstElementChild);
      }
      previous = entry.node;
    }
    const empty = $("term-block-empty");
    empty.hidden = Boolean(visible.length);
    empty.textContent = filter ? "没有匹配的命令。" : "暂无命令回执。用「写命令」运行，或查看 Agent 在这里执行的命令。";
    bottom.hidden = !oldest;
    updateGroup();
  }
  async function refreshBlocks(earlier = false) {
    if (mode !== "blocks") return;
    if (blockRead) { if (!earlier) blockRead.again = true; return; }
    const read = blockRead = {again:false,marks:markVersion};
    const more = $("term-block-earlier");
    more.disabled = true;
    try {
      const data = await request("blocks",earlier ? {before:oldest} : {});
      if (!data || read !== blockRead) return;
      if (read.marks === markVersion) marks = data.bookmarks;
      const requested = requestedBlock;
      const added = new Set(data.blocks.map(row => row.id));
      const existing = blockItems.filter(row => !added.has(row.id));
      if (earlier || !existing.length) oldest = data.before;
      blockItems = earlier ? [...existing,...data.blocks] : [...data.blocks,...existing];
      showBlocks();
      if (!requested) return;
      requestedBlock = null;
      if (revealBlock(requested)) return;
      // A visible anchor can be many pages old. Read exactly that block
      // instead of downloading history or guessing at a nearby command.
      const result = await request("context",{ids:[requested]});
      if (!result || read !== blockRead) return;
      blockItems.push(result.blocks[0]);
      showBlocks();
      revealBlock(requested);
    } catch (error) {
      if (read === blockRead) {
        const empty = $("term-block-empty");
        empty.hidden = false; empty.replaceChildren(message(ctx.errorText(error),true));
      }
    } finally {
      if (read === blockRead) {
        blockRead = null; more.disabled = false;
        if (read.again) void refreshBlocks();
      }
    }
  }
  function blocks() {
    const filter = input("筛选命令","search");
    filter.id = "term-block-filter"; filter.placeholder = "筛选命令";
    filter.addEventListener("input",showBlocks);
    const selected = el("div",null,"term-line");
    selected.id = "term-block-group"; selected.hidden = true;
    const list = el("div",null,"term-scroll"), rows = el("div");
    rows.id = "term-block-list";
    const empty = message("正在读取…"); empty.id = "term-block-empty";
    const earlier = button("查看更早的命令",() => refreshBlocks(true),"history",true);
    earlier.id = "term-block-earlier"; earlier.hidden = true;
    list.append(rows,empty,earlier);
    body.append(filter,selected,list);
    refreshBlocks();
  }

  function output(block, initialQuery, version) {
    const field = input("搜索输出","search");
    field.id = "term-query";
    field.placeholder = block ? "搜索这条命令的输出" : "搜索整个会话";
    field.value = initialQuery;
    field.maxLength = 256;
    const head = el("div",null,"term-search-line");
    const details = el("div",null,"term-filter");
    const exclude = input("排除行","search");
    exclude.placeholder = "排除包含这些内容的行";
    exclude.maxLength = 256;
    const list = el("div",null,"term-scroll term-lines");
    list.tabIndex = 0;
    list.dataset.sensitive = "";
    const foot = el("div",null,"term-line");
    const info = message("");
    const prev = button("上一个结果",() => move(-1),"up");
    const next = button("下一个结果",() => move(1),"down");
    const more = button("继续搜索",() => fetchPage(cursor),"down",true);
    const toggles = button("搜索选项",() => {
      details.hidden = !details.hidden;
      toggles.setAttribute("aria-expanded",String(!details.hidden));
    },"settings");
    toggles.setAttribute("aria-expanded","false");
    details.hidden = true;
    const controls = el("div",null,"term-line");
    const filters = {regex:false,case_sensitive:false,context:0};
    const data = new Map();
    let found = [], position = -1, cursor = null, reading = false, timer, page, frozen = false;
    let earlier = [], previousOffset = null, follow = !block && !initialQuery, showingMarks = false, nextCursor = 0, cutoff, statusText = "";
    const labels = new Map();
    function cancelTimer() { clearTimeout(timer); timer = null; }
    controller.signal.addEventListener("abort",cancelTimer,{once:true});
    const pause = button("暂停跟随",() => {
      if (follow) {
        follow = false; frozen = true;
        cancelTimer(); pageRun?.abort(); reading = false;
        info.textContent = "已暂停跟随";
        updateButtons();
      } else {
        frozen = false;
        follow = true;
        fetchPage(null,true);
      }
    },"stop");
    pause.hidden = !!block;
    const star = button("书签",() => {
      if (showingMarks) { start(); return; }
      showMarks();
    },"mark");
    const back = button("上一页",previousPage,"back");
    function previousPage() {
      if (reading) return;
      follow = false; frozen = true;
      if (earlier.length) fetchPage(earlier.pop(),false,true);
      else if (previousOffset != null) fetchPage(null,false,true,previousOffset);
    }
    function updateButtons() {
      const label = follow ? "暂停跟随" : "跟随最新输出";
      if (pause.title !== label) window.rmgTerminalKit.label(pause,label,follow ? "stop" : "play");
      pause.setAttribute("aria-pressed",String(follow));
      star.setAttribute("aria-pressed",String(showingMarks));
      back.hidden = showingMarks || !earlier.length && previousOffset == null;
      more.hidden = showingMarks || cursor == null || follow;
      back.disabled = more.disabled = reading;
      prev.disabled = showingMarks || !found.length && back.hidden;
      next.disabled = showingMarks || !found.length && cursor == null;
      copyPage.disabled = showingMarks || !data.size;
    }
    function move(by) {
      if (by < 0 && position <= 0 && !back.hidden) { previousPage(); return; }
      if (by > 0 && position === found.length-1 && cursor != null) { fetchPage(cursor); return; }
      if (!found.length) return;
      found[position]?.classList.remove("term-current");
      position = (position < 0 && by < 0 ? found.length - 1 : (position + by + found.length) % found.length);
      found[position].classList.add("term-current");
      found[position].scrollIntoView({block:"nearest"});
      info.textContent = (position + 1) + " / " + found.length + statusText;
    }
    const preset = el("select");
    preset.setAttribute("aria-label","常用过滤");
    const defaults = [
      {name:"全部输出",query:""},
      {name:"异常和失败",query:"err(or)?|fail(ed)?|panic|fatal|失败|异常|超时",regex:true},
      {name:"版本回读",query:"version|revision|版本|build[-_ ]?id",regex:true},
      {name:"TI 结果",query:"\\b(TI|PASS|FAIL|SKIP|verdict)\\b|通过|未通过",regex:true}
    ];
    let custom = loadPreference("filters",[]);
    if (!Array.isArray(custom)) custom = [];
    custom = custom.filter(row => typeof row?.query === "string" && row.query.length <= 256 &&
      typeof row.exclude === "string" && row.exclude.length <= 256 && !privateText(row.query + row.exclude)).slice(0,8);
    function presets() {
      preset.replaceChildren(new Option("常用过滤",""));
      [...defaults,...custom].forEach((row,index) => preset.append(new Option(row.name || row.query || "排除 " + row.exclude,String(index))));
    }
    presets();
    const removeFilter = button("移除过滤",() => {
      if (Number(preset.value) < defaults.length) return;
      custom.splice(Number(preset.value)-defaults.length,1);
      save("filters",custom); presets(); removeFilter.hidden = true; flash("已移除过滤。");
    },"close");
    removeFilter.hidden = true;
    const saveFilter = button("保存过滤",() => {
      const query = field.value;
      if (!query && !exclude.value || privateText(query + " " + exclude.value)) { flash("请填写不含凭据的过滤条件。",true); return; }
      const item = {query,exclude:exclude.value,...filters};
      const existing = custom.findIndex(row => JSON.stringify(row) === JSON.stringify(item));
      if (existing < 0 && custom.length >= 8) { flash("最多保留 8 个过滤条件，请先移除一个。",true); return; }
      if (existing < 0) custom.push(item);
      const saved = save("filters",custom);
      presets(); preset.value = String(defaults.length + (existing < 0 ? custom.length-1 : existing));
      removeFilter.hidden = false;
      flash(saved ? "已保存在本机。" : "过滤仅在本窗口生效。");
    },"mark",true);
    function adjust(key,value) {
      filters[key] = value;
      preset.value = ""; removeFilter.hidden = true;
      schedule();
    }
    function config() {
      controls.replaceChildren(check("正则", filters.regex,v => adjust("regex",v)),
        check("区分大小写",filters.case_sensitive,v => adjust("case_sensitive",v)),
        options("上下文",[[0,"无"],[1,"1 行"],[2,"2 行"],[4,"4 行"],[8,"8 行"]],filters.context,v => adjust("context",Number(v))));
    }
    config();
    preset.addEventListener("change",() => {
      if (preset.value === "") return;
      const row = [...defaults,...custom][Number(preset.value)];
      field.value = row.query;
      exclude.value = row.exclude || "";
      filters.regex = !!row.regex; filters.case_sensitive = !!row.case_sensitive; filters.context = row.context || 0;
      removeFilter.hidden = Number(preset.value) < defaults.length;
      config(); start();
    });
    const saveBar = el("div",null,"term-line");
    saveBar.append(preset,saveFilter,removeFilter);
    details.append(exclude,controls,saveBar);
    head.append(field,prev,next,toggles);
    const rawButton = button("回到原始输出",() => {
      if (chosenBlock) direct.locateCommand(chosenBlock.id);
      close(false); direct.focus();
    },"terminal");
    const copyPage = button("复制当前结果",() => copyText([...data.values()].map(row => row.text).join("\n")),"copy");
    foot.append(info,back,more,pause,star,copyPage,rawButton);
    body.append(head,details);
    if (block) {
      const local = el("div",null,"term-line");
      local.append(el("code",block.command),button("整个会话",() => open("output",null,field.value)));
      body.append(local);
    }
    body.append(list,foot);
    function highlight(text,line) {
      if (!line.hits?.length) { text.textContent = line.text || " "; return; }
      // Unicode code points, not UTF-16 units. Never re-run user regexes on the UI thread.
      const codepoints = Array.from(line.text);
      let at = 0;
      for (const [start,end] of line.hits) {
        text.append(codepoints.slice(at,start).join(""),el("mark",codepoints.slice(start,end).join("")));
        at = end;
      }
      text.append(codepoints.slice(at).join(""));
    }
    function paint(page,backwards) {
      const fragment = document.createDocumentFragment();
      const anchor = found[position]?.dataset.offset;
      data.clear(); found = []; position = -1;
      for (const line of page.lines) {
        const row = el("div",null,"term-output-row");
        row.dataset.offset = line.offset;
        const text = el("code");
        highlight(text,line);
        row.append(bookmark(line.offset,() => {
          if (marks.includes(line.offset)) labels.set(line.offset,line.text.slice(0,140));
          else labels.delete(line.offset);
        }),text);
        if (marks.includes(line.offset)) labels.set(line.offset,line.text.slice(0,140));
        if (line.match) {
          found.push(row);
          if (field.value) row.classList.add("term-match");
        }
        if (line.clipped) text.title = "本行过长，仅显示片段";
        data.set(line.offset,line);
        fragment.append(row);
      }
      if (!found.length && !page.lines.length) fragment.append(message(page.gap ? "该段记录已轮转。" :
        page.has_more ? "本页没有匹配项，请继续搜索。" : "没有匹配的输出。"));
      list.replaceChildren(fragment);
      const detail = [page.gap && "日志有缺口",page.clipped && "片段",page.masked && "已隐藏敏感行",
        page.earlier && follow && "仅末尾",page.has_more && "还有更多"].filter(Boolean);
      statusText = detail.length ? " · " + detail.join(" · ") : "";
      info.textContent = found.length + " 行" + statusText;
      info.classList.toggle("term-warning",page.gap || page.clipped);
      if (anchor) position = found.findIndex(row => row.dataset.offset === anchor);
      if (backwards && found.length) { position = found.length-1; move(0); }
      else if (follow) list.scrollTop = list.scrollHeight;
      else if (field.value && found.length) move(position < 0 ? 1 : 0);
      else list.scrollTop = 0;
      updateButtons();
    }
    function start() {
      frozen = false; showingMarks = false; follow = !field.value && !exclude.value && !block;
      earlier = []; page = undefined; cursor = previousOffset = null;
      fetchPage(null,follow);
    }
    function schedule() {
      cancelTimer();
      pageRun?.abort();
      timer = setTimeout(() => { timer = null; if (version === revision) start(); },160);
    }
    async function fetchPage(offset = null, tail = false, backwards = false, before = null) {
      if (version !== revision) return;
      cancelTimer();
      pageRun?.abort();
      const op = pageRun = new AbortController();
      const markRead = markVersion;
      const active = () => revision === version && pageRun === op && !op.signal.aborted;
      if (!tail && !backwards && page != null && offset != null && !showingMarks) earlier.push(page);
      if (offset == null) earlier = [];
      page = offset;
      showingMarks = false;
      reading = true;
      if (!tail || !data.size) info.textContent = "正在搜索…";
      updateButtons();
      try {
        let answer, scan = 0;
        // Limit each browser turn to bounded reads. Empty pages advance on
        // the original cursor, never by the length of normalized text.
        do {
          answer = await request("output",{...filters,query:field.value,exclude:exclude.value,
            ...(block ? {block:block.id} : {}),
            ...(before != null ? {before_offset:before} : offset == null ? {tail} : {offset}),limit:180},op);
          if (!active() || !answer) return;
          if (before != null || (answer.next_offset <= offset && offset != null)) break;
          offset = answer.next_offset;
        } while (!answer.lines.length && answer.has_more && !tail && ++scan < 16);
        if (markRead === markVersion) marks = answer.bookmarks;
        page = field.value || exclude.value ? answer.offset : (answer.lines[0]?.offset ?? answer.offset);
        // Exact previously visited pages take precedence for searches with context.
        previousOffset = field.value || exclude.value ? null : answer.previous_offset;
        cursor = answer.has_more ? answer.next_offset : null;
        cutoff = answer.end;
        paint(answer,backwards);
      } catch (error) {
        if (active()) {
          list.replaceChildren(message(ctx.errorText(error),true)); info.textContent = "";
          data.clear(); found = []; previousOffset = cursor = null; updateButtons();
        }
      } finally {
        if (pageRun === op) {
          reading = false;
          if (active()) updateButtons();
          if (follow && nextCursor > cutoff && active()) {
            nextCursor = 0; refreshLive?.();
          }
        }
      }
    }
    async function showMarks() {
      cancelTimer(); pageRun?.abort(); reading = false;
      follow = false; showingMarks = true; found = []; position = -1; data.clear(); updateButtons();
      info.textContent = "书签";
      list.replaceChildren(message("正在读取…"));
      const op = pageRun = new AbortController();
      try {
        const markRead = markVersion;
        const catalog = await request("blocks",{limit:1},op);
        if (!catalog) return;
        if (markRead === markVersion) marks = catalog.bookmarks;
        list.replaceChildren();
        if (!marks.length) list.append(message("点击输出行左侧的书签图标，标记原始位置。"));
        // Save only the byte bookmark. A snippet is read from the retained
        // source on demand, never copied to local storage or the database.
        const visible = new IntersectionObserver(entries => {
          for (const entry of entries) {
            if (!entry.isIntersecting || op.signal.aborted) continue;
            const item = entry.target, offset = Number(item.dataset.jump);
            visible.unobserve(item);
            request("output",{offset,limit:1},op).then(result => {
              const line = result?.lines[0];
              if (!result || !item.isConnected) return;
              const text = result.base_offset > offset ? "原始位置已轮转" :
                line?.offset === offset && line.text.trim() ? line.text.slice(0,140) : "位置 " + offset;
              item.querySelector("span").textContent = text;
            }).catch(() => { /* The numeric location remains usable. */ });
          }
        },{root:list});
        op.signal.addEventListener("abort",() => visible.disconnect(),{once:true});
        for (const offset of marks) {
          const row = el("div",null,"term-line term-bookmark");
          const jump = button("位置 " + offset,() => {
            // A bookmark points to the whole session rather than to a
            // similarly named command in the current selection.
            if (block) { open("output"); panel.dispatchEvent(new CustomEvent("term-jump",{detail:offset})); return; }
            jumpTo(offset);
          },"right",true);
          jump.dataset.jump = String(offset);
          if (labels.get(offset)) jump.querySelector("span").textContent = labels.get(offset);
          else visible.observe(jump);
          row.append(jump,bookmark(offset,() => { row.remove(); if (!marks.length) showMarks(); }));
          list.append(row);
        }
      } catch (error) { if (!op.signal.aborted) list.replaceChildren(message(ctx.errorText(error),true)); }
    }
    function jumpTo(offset) {
      field.value = exclude.value = "";
      preset.value = ""; removeFilter.hidden = true;
      filters.regex = filters.case_sensitive = false; filters.context = 0; config();
      follow = false; earlier = []; previousOffset = null; frozen = true;
      fetchPage(offset);
    }
    panel.addEventListener("term-jump",event => jumpTo(event.detail),{signal:controller.signal});
    refreshLive = value => {
      if (!follow || frozen || block || showingMarks || version !== revision) return;
      nextCursor = value ?? nextCursor;
      if (!reading && (value == null || value !== cutoff) && !timer) {
        timer = setTimeout(() => { timer = null; if (version === revision && follow && !frozen) fetchPage(null,true); },300);
      }
    };
    list.addEventListener("scroll", () => {
      if (follow && list.scrollHeight - list.scrollTop - list.clientHeight > 32) {
        follow = false; frozen = true; cancelTimer(); pageRun?.abort(); reading = false; info.textContent = "已暂停跟随"; updateButtons();
      }
    },{passive:true});
    for (const box of [field,exclude]) {
      box.addEventListener("input",event => {
        if (!event.isComposing) { preset.value = ""; removeFilter.hidden = true; schedule(); }
      });
      box.addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.isComposing) {
          event.preventDefault();
          if (timer) { clearTimeout(timer); timer = null; start(); } else move(event.shiftKey ? -1 : 1);
        }
      });
    }
    field.focus({preventScroll:true});
    start();
  }

  function timeline(version) {
    const feed = el("div",null,"term-scroll term-events");
    const links = el("div",null,"term-run-links");
    links.hidden = true;
    feed.append(links);
    function related(page) {
      if (!page.runs) return;
      links.hidden = !page.runs.length;
      const items = page.runs.map(run => {
        const action = button(run.name,() => window.rmgTerminalGuide({run_id:run.id}),"guide",true);
        action.append(el("small",clock(run.created_at) + " · " + status(run)));
        return action;
      });
      links.replaceChildren(el("strong",page.runs_limited ? "最近 12 次关联验证" : "相关验证"),...items);
    }
    const footer = el("div",null,"term-line");
    const more = button("读取更多",() => load(true),"down",true);
    const label = message("正在读取…");
    footer.append(label,more);
    body.append(feed,footer);
    const names = {claim:"已接管",release:"已归还",abandon:"等待人工归还",disconnect:"连接断开",close:"关闭连接",
      input:"已输入",interrupt:"中断",leave:"退出前台",command_update:"命令更新",expired:"控制权过期",
      handoff:"交接",resume:"已接回",after_command:"已预约接管"};
    let cursor = 0, busy = false, total = 0, morePages = false, again = false;
    const receipts = new Map();
    async function load(force = false) {
      if (version !== revision || morePages && !force) return;
      if (busy) { again = true; return; }
      more.disabled = busy = true;
      try {
        let page, count = 0;
        do {
          page = await request("timeline",{after_event:cursor});
          if (!page || version !== revision) return;
          const follow = feed.scrollHeight - feed.clientHeight - feed.scrollTop < 32 && !feed.matches(":focus-within");
          related(page);
          cursor = page.after_event;
          for (const item of page.events) {
            if ((!names[item.kind] || item.kind === "input" && item.mode === "direct") && !item.block) continue;
            if (item.block && receipts.has(item.block)) {
              const receipt = receipts.get(item.block);
              receipt.textContent = status(item); receipt.dataset.commandTone = item.state;
              continue;
            }
            const event = el("div",null,"term-event");
            const name = item.actor?.name || (item.actor?.kind === "console" ? "控制台" : "终端");
            const label = el("strong",item.block ? status(item) : names[item.kind]);
            event.append(el("time",clock(item.at)),el("span",name),label);
            if (item.block) {
              receipts.set(item.block,label); label.dataset.commandTone = item.state;
              event.append(button("查看命令输出",() => focusBlock(item.block),"right"));
            }
            feed.append(event); total++;
          }
          if (follow && !links.contains(document.activeElement) && (links.hidden || total > page.events.length)) {
            feed.scrollTop = feed.scrollHeight;
          }
        } while (page.has_more && ++count < 6);
        morePages = page.has_more;
        more.hidden = !morePages;
        label.textContent = total ? total + " 条事件" : "暂无交接或命令事件";
      } catch (error) { label.textContent = ctx.errorText(error); }
      finally {
        busy = more.disabled = false;
        if (again) { again = false; void load(); }
      }
    }
    refreshLive = () => load();
    load();
  }
  function observe(record,log,events) {
    if (record.id !== id || panel.hidden) return;
    if (mode === "output") { refreshLive?.(log.next_offset); return; }
    if (!events.length) return;
    if (mode === "timeline") refreshLive?.();
    else if (mode === "blocks" && events.some(item => item.mode === "shell" || item.command_receipt)) {
      clearTimeout(refreshTimer); refreshTimer = setTimeout(() => refreshBlocks(),180);
    }
  }
  return {close, focusBlock, refreshBlocks, observe, isOpen:() => !panel.hidden, search:value => open("output",null,value),
    toggle:key => mode === key && !chosenBlock ? close() : open(key)};
};

// A guide uses the same saved definition or frozen run. All actions go back
// through the original selection, device binding, approval and recovery paths.
window.rmgTerminalGuide = async function (params) {
  const {el,button,modal,clock,status,copy} = window.rmgTerminalKit;
  const dialog = modal(params.run_id ? "验证时间线" : "操作手册","term-guide");
  const body = el("div",null,"term-guide-body");
  const foot = el("div",null,"term-guide-footer");
  const message = el("p","正在读取…","small");
  message.setAttribute("role","status");
  body.append(message);
  dialog.append(body,foot);
  dialog.showModal();
  const labels = {local:"本机",remote:"远程命令",session:"共享终端",transfer:"传输",job:"后台任务",
    confirm:"人工确认",test:"交互测试",report:"报告"};
  const facts = {version_id:"运行版本",expected_version:"预期版本",sha256:"SHA-256",exit_code:"退出码",
    bytes:"字节数",test:"交互测试",script_sha256:"脚本 SHA-256"};
  const gates = {pass:"通过",fail:"失败",unknown:"未知",not_evaluated:"未判定",inconclusive:"证据不足",pending:"等待中"};
  const changes = {head:"提交",state:"状态",sha256:"文件摘要",bytes:"文件大小",script_sha256:"脚本",
    action:"命令",workspace:"目录",version_id:"运行版本",expected_version:"预期版本",target:"设备",
    target_generation:"设备身份",version_matched:"版本核对",verdict:"测试判定",membership:"步骤",exit_code:"退出码"};
  function link(name,event,detail) {
    return button(name,() => {
      dialog.close();
      document.dispatchEvent(new CustomEvent(event,{detail}));
    },"right",true);
  }
  try {
    const run = await window.rmgDashboard.api("terminal/guide","POST",params);
    if (!dialog.open || !window.rmgDashboard.hasToken()) return;
    const summary = [run.name,"修订 " + run.revision];
    if (run.id) summary.push(status(run));
    if (run.id && run.timeline.some(item => item.kind === "test")) summary.push("TI " + (gates[run.test_verdict] || "未确认"));
    body.replaceChildren(el("strong",summary.join(" · ")));
    if (run.baseline) {
      const base = el("div",null,"term-line");
      base.append(el("span","与此前成功运行相比 · " + run.changes.length + " 处变化"),
        link("查看基线","rmg:select-workflow-run",{id:run.baseline}));
      body.append(base);
      for (const row of run.changes.slice(0,40)) {
        const change = row.changed ? "已变化" : String(row.before ?? "—") + " → " + String(row.after ?? "—");
        body.append(el("p",row.id + " · " + (changes[row.field] || row.field) + "  " + change,"small"));
      }
      if (run.changes.length > 40) body.append(el("p","显示前 40 处变化，完整记录见运行报告。","small"));
    }
    const list = el("ol");
    for (const step of run.steps || run.timeline || []) {
      const row = el("li");
      const head = el("div",null,"term-line");
      head.append(el("strong",step.label || step.id));
      if (step.state !== "planned") {
        const result = el("span",status(step)); result.dataset.commandTone = step.state; head.append(result);
      }
      const detail = [labels[step.kind] || step.kind,step.role,clock(step.started_at),
        step.needs?.length ? "依赖 " + step.needs.join("、") : "",
        step.when === "failure" ? "前置失败时执行" : step.when === "settled" ? "前置结束后执行" : ""].filter(Boolean);
      row.append(head,el("small",detail.join(" · ")));
      if (step.checks?.length) row.append(el("p",step.checks.join(" · ")));
      if (step.kind === "test" && run.id) row.append(el("p","TI " + (gates[step.verdict] || "未确认")));
      if (step.version_matched != null) row.append(el("p",step.version_matched ? "版本一致" : "版本未确认一致",
        step.version_matched ? "" : "term-warning"));
      for (const [key,label] of Object.entries(facts)) {
        if (step[key] != null) row.append(el("div",label + "  " + step[key],"term-evidence"));
      }
      if (step.log_incomplete || step.output_truncated || step.stderr_truncated) row.append(el("p","部分输出不可用","term-warning"));
      for (const event of run.handoffs || []) {
        if (event.step !== step.id) continue;
        const name = {claim:"接管",release:"归还",abandon:"等待人工归还",expired:"控制权过期",
          interrupt:"中断",disconnect:"断开",close:"关闭"}[event.kind] || "交接";
        row.append(el("p",[clock(event.at),event.actor.name || "终端",name].join(" · "),"small"));
      }
      const links = el("div",null,"term-line");
      if (run.id) links.append(link("查看步骤","rmg:select-workflow-run",{id:run.id,stepId:step.id}));
      if (step.session_id) links.append(link("原终端","rmg:select-session",{id:step.session_id}));
      if (step.test_run_id) links.append(link("测试回执","rmg:open-testing",{tab:"run",id:step.test_run_id}));
      if (links.childElementCount) row.append(links);
      list.append(row);
    }
    body.append(list);
    if (run.handoffs_limited) body.append(el("p","仅显示前 100 条交接。","small"));
    message.textContent = "";
    const copyGuide = button("复制 Markdown",async () => {
      message.textContent = await copy(run.markdown) ? "已复制" : "浏览器未允许复制，请使用下载。";
    },"copy",true);
    const download = button("下载手册",() => {
      const url = URL.createObjectURL(new Blob([run.markdown],{type:"text/markdown;charset=utf-8"}));
      const a = el("a");
      a.href = url; a.download = "remote-mng-guide-r" + run.revision + ".md"; a.click();
      setTimeout(() => URL.revokeObjectURL(url),1000);
    },"guide",true);
    foot.append(message,copyGuide,download);
    if (!run.id) foot.append(link("核对任务","rmg:select-workflow",{id:run.workflow_id,revision:run.revision}));
  } catch (error) { message.textContent = error.message; }
};
document.addEventListener("rmg:workflow-run-actions",event => {
  const {run,toolbar} = event.detail;
  const show = window.rmgTerminalKit.button("验证时间线",() => window.rmgTerminalGuide({run_id:run.id}));
  show.dataset.wfRunAction = "guide";
  toolbar.append(show);
});
