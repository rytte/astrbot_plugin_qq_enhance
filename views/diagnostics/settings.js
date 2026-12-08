const modeLabels = { off: "关闭", context: "仅记录上下文", respond: "记录并允许回复" };

const categoryByGroup = {
  platform: "平台与事件",
  interaction_response: "平台与事件",
  notice_events: "平台与事件",
  request_notifications: "平台与事件",
  toolsets: "工具与权限",
  permissions: "工具与权限",
  confirmation: "工具与权限",
  inbound: "消息与会话",
  debounce: "消息与会话",
  dialogue: "消息与会话",
  message_id_tag: "消息与会话",
  voice_recognition: "消息与会话",
  cross_session_handoff: "消息与会话",
  temporary_sessions: "消息与会话",
  web_reader: "网页与文件",
  files: "网页与文件",
  network: "网页与文件",
  events: "日志与限制",
  audit: "日志与限制",
  limits: "日志与限制",
};

function withText(tag, value, className) {
  const node = document.createElement(tag);
  node.textContent = value;
  if (className) node.className = className;
  return node;
}

function createOperationPicker(operations, packs, selected, onChange) {
  const picker = document.createElement("div");
  picker.className = "operation-picker";
  const total = withText("small", "", "settings-hint");
  const search = document.createElement("input");
  search.type = "search";
  search.placeholder = "搜索操作";
  search.setAttribute("aria-label", "搜索操作");
  const empty = withText("p", "没有匹配的操作", "empty");
  empty.hidden = true;
  const panels = [];
  picker.append(search, total);

  for (const [index, pack] of packs.options.entries()) {
    const items = operations.filter((operation) => operation.pack === pack);
    if (!items.length) continue;
    const name = packs.labels?.[index] ?? pack;
    const panel = document.createElement("details");
    panel.className = "operation-pack";
    const count = withText("small", "", "settings-hint");
    const summary = withText("summary", "", "disclosure-summary operation-pack-summary");
    summary.append(withText("span", name), count);

    const bulkLabel = withText("label", "", "operation-pack-select");
    const bulk = document.createElement("input");
    bulk.type = "checkbox";
    bulk.setAttribute("aria-label", `选择全部${name}操作`);
    bulkLabel.append(bulk, "选择整包");
    bulk.addEventListener("change", () => {
      for (const { id } of items) setSelected(id, bulk.checked);
      update();
    });

    const choices = document.createElement("div");
    choices.className = "operation-choices";
    const rows = items.map(({ id, name: operationName }) => {
      const row = document.createElement("label");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.addEventListener("change", () => {
        setSelected(id, box.checked);
        update();
      });
      row.append(box, withText("span", operationName));
      choices.append(row);
      return { id, box, row, searchText: `${name} ${operationName} ${id}`.toLowerCase() };
    });
    panels.push({ panel, bulk, count, rows });
    panel.append(summary, bulkLabel, choices);
    picker.append(panel);
  }
  picker.append(empty);

  function setSelected(id, checked) {
    if (checked) selected.add(id);
    else selected.delete(id);
  }

  function renderSelection() {
    total.textContent = `已选 ${selected.size} / ${operations.length} 项`;
    for (const { bulk, count, rows } of panels) {
      let checked = 0;
      for (const { id, box } of rows) {
        box.checked = selected.has(id);
        checked += Number(box.checked);
      }
      bulk.checked = checked === rows.length;
      bulk.indeterminate = checked > 0 && checked < rows.length;
      count.textContent = `${checked} / ${rows.length}`;
    }
  }

  function update() {
    renderSelection();
    onChange(selected);
  }

  search.addEventListener("input", () => {
    const query = search.value.trim().toLowerCase();
    for (const { panel, rows } of panels) {
      for (const { row, searchText } of rows) row.hidden = !searchText.includes(query);
      panel.hidden = rows.every(({ row }) => row.hidden);
      if (query && !panel.hidden) panel.open = true;
    }
    empty.hidden = panels.some(({ panel }) => !panel.hidden);
  });

  renderSelection();
  return picker;
}

function enabledOperations(operations, toolsets) {
  const packs = new Set(toolsets.enabled_packs);
  const disabled = new Set(toolsets.disabled_operations);
  return new Set(operations.filter(({ id, tool, pack }) =>
    (!packs.size || packs.has(pack)) && !disabled.has(tool) && !disabled.has(id),
  ).map(({ id }) => id));
}

function updateToolsets(operations, toolsets, original, selected) {
  const previous = enabledOperations(operations, original);
  if (previous.size === selected.size && [...selected].every((id) => previous.has(id))) {
    Object.assign(toolsets, original);
    return;
  }

  const enabled = operations.filter(({ id }) => selected.has(id));
  const packs = new Set(enabled.map(({ pack }) => pack));
  const enabledTools = new Set(enabled.map(({ tool }) => tool));
  const previousRules = new Set(original.disabled_operations);
  const disabled = new Set();
  for (const { id, tool, pack } of operations) {
    if (selected.has(id)) continue;
    if (!enabledTools.has(tool) && (!packs.size || previousRules.has(tool))) {
      disabled.add(tool);
    } else if (packs.has(pack) || previousRules.has(id)) {
      disabled.add(id);
    }
  }

  // An empty pack list means all packs. Explicit tool rules represent zero operations.
  toolsets.enabled_packs = [...packs];
  toolsets.disabled_operations = [...disabled];
}

function createControl(rule, value, id, title, change) {
  let control;
  let number;
  const caption = withText(rule.type === "list" && rule.options ? "span" : "label", title);
  let read = (input) => input.value;

  if (rule.type === "list" && rule.options) {
    control = document.createElement("details");
    control.className = "settings-options";
    const summary = withText("summary", `已选 ${value.length} 项`);
    const options = document.createElement("div");
    const selected = new Set(value);
    for (const [index, option] of rule.options.entries()) {
      const choice = document.createElement("label");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = selected.has(option);
      checkbox.addEventListener("change", () => {
        if (checkbox.checked) selected.add(option);
        else selected.delete(option);
        summary.textContent = `已选 ${selected.size} 项`;
        change([...selected]);
      });
      choice.append(checkbox, rule.labels?.[index] ?? option);
      options.append(choice);
    }
    control.append(summary, options);
    control.setAttribute("aria-labelledby", `${id}-label`);
  } else {
    if (rule.options) {
      control = document.createElement("select");
      for (const [index, option] of rule.options.entries()) {
        control.append(new Option(rule.labels?.[index] ?? modeLabels[option] ?? option, option));
      }
    } else if (rule.type === "text" || rule.type === "list") {
      control = document.createElement("textarea");
      control.rows = rule.type === "list" ? 3 : 6;
      if (rule.type === "list") {
        value = value.join("\n");
        read = (input) => input.value.split("\n").map((line) => line.trim()).filter(Boolean);
      }
    } else {
      control = document.createElement("input");
      if (rule.type === "bool") {
        control.type = "checkbox";
        control.checked = value;
        read = (input) => input.checked;
      } else if (rule.type === "int" || rule.type === "float") {
        number = control;
        control.type = "number";
        control.required = true;
        control.step = rule.type === "int" ? "1" : "any";
        if (rule.minimum != null) control.min = rule.minimum;
        if (rule.maximum != null) control.max = rule.maximum;
        read = (input) => input.valueAsNumber;
      }
    }
    control.value = value;
    control.addEventListener("input", () => change(read(control)));
    caption.htmlFor = id;
  }

  caption.id = `${id}-label`;
  control.id = id;
  control.setAttribute("aria-describedby", `${id}-hint`);
  return { control, caption, number };
}

export function setupSettings(bridge, refreshDiagnostics) {
  const toggle = document.getElementById("settings-toggle");
  const editor = document.getElementById("settings-editor");
  const form = document.getElementById("settings-form");
  const fields = document.getElementById("settings-fields");
  const categories = document.getElementById("settings-categories");
  const search = document.getElementById("settings-search");
  const expand = document.getElementById("settings-expand");
  const collapse = document.getElementById("settings-collapse");
  const status = document.getElementById("settings-status");
  const empty = document.getElementById("settings-empty");
  const retry = document.getElementById("settings-retry");
  const save = document.getElementById("settings-save");
  const reset = document.getElementById("settings-reset");
  let saved;
  let draft;
  let groups = [];
  let selectedCategory = "";
  let openBeforeSearch;
  let busy = false;

  function showStatus(message, tone = "muted") {
    status.className = `settings-status ${tone}`;
    status.textContent = message;
  }

  function updateActions() {
    const dirty = JSON.stringify(draft) !== JSON.stringify(saved?.config);
    save.disabled = reset.disabled = busy || !dirty;
    fields.disabled = retry.disabled = busy;
    expand.disabled = collapse.disabled = busy || !empty.hidden;
  }

  function filterFields(revealMatches = false) {
    const query = search.value.trim().toLowerCase();
    if (query && !openBeforeSearch) {
      openBeforeSearch = new Set(groups.filter(({ panel }) => panel.open).map(({ key }) => key));
    }
    if (!query && openBeforeSearch) {
      for (const { key, panel } of groups) panel.open = openBeforeSearch.has(key);
      openBeforeSearch = undefined;
    }
    for (const { category, entries, panel } of groups) {
      for (const entry of entries) {
        entry.row.hidden = query ? !entry.searchText.includes(query) : !entry.visible();
      }
      panel.hidden = (selectedCategory && selectedCategory !== category)
        || entries.every(({ row }) => row.hidden);
      if (query && revealMatches && !panel.hidden) panel.open = true;
    }
    empty.hidden = groups.some(({ panel }) => !panel.hidden);
    updateActions();
  }

  function selectCategory(category) {
    selectedCategory = category;
    for (const button of categories.children) {
      button.setAttribute("aria-pressed", String(button.dataset.category === category));
    }
    filterFields(true);
  }

  function renderCategories() {
    const labels = [...new Set(groups.map(({ category }) => category))];
    if (!labels.includes(selectedCategory)) selectedCategory = "";
    categories.replaceChildren();
    for (const category of ["", ...labels]) {
      const button = withText("button", category || "全部配置", "settings-category");
      button.type = "button";
      button.dataset.category = category;
      button.setAttribute("aria-pressed", String(category === selectedCategory));
      button.addEventListener("click", () => selectCategory(category));
      categories.append(button);
    }
  }

  function renderFields() {
    const openGroups = new Set(groups.filter(({ panel }) => panel.open).map(({ key }) => key));
    groups = [];
    fields.replaceChildren();
    let fieldIndex = 0;

    function addFields(schema, values, group, grid, parents = [], visible = () => true) {
      for (const [key, rule] of Object.entries(schema)) {
        if (rule.invisible) continue;
        if (group.key === "toolsets" && key === "enabled_packs") continue;
        const path = [...parents, [key, rule]];
        const active = () => visible() && Object.entries(rule.condition ?? {})
          .every(([dependency, expected]) => values[dependency] === expected);
        if (rule.type === "object") {
          addFields(rule.items, values[key], group, grid, path, active);
          continue;
        }

        const enabledPicker = group.key === "toolsets" && key === "disabled_operations";
        const confirmationPicker = group.key === "confirmation" && key === "operations";
        const title = enabledPicker ? "启用的模型操作" : path.map(([, item]) => item.description).join(" / ");
        const id = `setting-${fieldIndex++}`;
        const row = document.createElement("div");
        row.className = `settings-field${rule.type === "bool" ? " settings-boolean" : ""}`;
        const hints = [rule.hint];
        let control;
        let caption;
        let number;
        if (enabledPicker || confirmationPicker) {
          const operations = enabledPicker ? saved.operations : saved.operations.filter(({ confirmable }) => confirmable);
          const selected = enabledPicker ? enabledOperations(operations, values) : new Set(values[key]);
          control = createOperationPicker(operations, saved.schema.toolsets.items.enabled_packs, selected, (selection) => {
            if (enabledPicker) {
              updateToolsets(operations, values, saved.config.toolsets, selection);
            } else {
              const original = saved.config.confirmation.operations;
              values[key] = selection.size === original.length && original.every((id) => selection.has(id))
                ? original : operations.filter(({ id }) => selection.has(id)).map(({ id }) => id);
            }
            updateActions();
          });
          caption = withText("span", title);
          caption.id = `${id}-label`;
          control.setAttribute("role", "group");
          control.setAttribute("aria-labelledby", caption.id);
          control.setAttribute("aria-describedby", `${id}-hint`);
          row.classList.add("settings-operation-field");
          hints[0] = enabledPicker
            ? "未勾选的操作均禁用。网页操作还受「启用网页阅读」控制。"
            : "勾选后，执行对应操作前需要二次确认。";
        } else {
          ({ control, caption, number } = createControl(rule, values[key], id, title, (value) => {
            values[key] = value;
            if (rule.type === "bool" || rule.options) filterFields();
            updateActions();
          }));
        }
        if (group.key === "notice_events" && (key === "mode" || key === "other_target_mode")) {
          if (rule.options.includes("respond")) {
            hints.push("选择忽略此事件、仅写入会话上下文，或写入上下文并允许模型回复。");
          }
          hints.push(parents.at(-1)?.[1].hint);
        }
        if (rule.minimum != null && rule.maximum != null) {
          hints.push(`范围 ${rule.minimum}–${rule.maximum}。`);
        }
        if (rule.type === "list" && !rule.options && !enabledPicker && !confirmationPicker) {
          hints.push("每行填写一项。");
        }
        const help = withText("small", hints.filter(Boolean).join(" "), "settings-hint");
        help.id = `${id}-hint`;
        row.append(caption, control, help);
        grid.append(row);
        const configKey = [group.key, ...path.map(([part]) => part)].join(".");
        group.entries.push({
          row,
          group,
          visible: active,
          number,
          configKey,
          searchText: `${saved.schema[group.key].description} ${title} ${help.textContent} ${configKey} ${enabledPicker ? "能力包 toolsets.enabled_packs" : ""}`.toLowerCase(),
        });
      }
    }

    for (const [key, rule] of Object.entries(saved.schema)) {
      const panel = document.createElement("details");
      panel.className = "settings-group";
      panel.open = openGroups.has(key);
      const summary = withText("summary", rule.description, "disclosure-summary settings-group-title");
      const grid = document.createElement("div");
      grid.className = "settings-grid";
      const group = { key, category: categoryByGroup[key] ?? "其他配置", panel, entries: [] };
      addFields(rule.items, draft[key], group, grid);
      panel.append(summary, grid);
      groups.push(group);
      fields.append(panel);
    }
    filterFields();
  }

  async function loadSettings() {
    busy = true;
    retry.hidden = true;
    showStatus("正在读取配置…");
    updateActions();
    try {
      if (!bridge) throw new Error("AstrBot 未初始化插件视图");
      await bridge.ready();
      saved = await bridge.apiGet("settings");
      draft = structuredClone(saved.config);
      renderFields();
      renderCategories();
      filterFields(true);
      form.hidden = false;
      showStatus("");
    } catch (error) {
      showStatus(`读取配置失败：${error.message}`, "error");
      retry.hidden = false;
    } finally {
      busy = false;
      updateActions();
    }
  }

  toggle.addEventListener("click", () => {
    editor.hidden = !editor.hidden;
    toggle.setAttribute("aria-expanded", String(!editor.hidden));
    toggle.textContent = editor.hidden ? "编辑配置" : "收起配置";
    if (!editor.hidden && !saved && !busy) void loadSettings();
  });
  search.addEventListener("input", () => filterFields(true));
  for (const button of [expand, collapse]) {
    button.addEventListener("click", () => {
      for (const { panel } of groups) {
        if (!panel.hidden) panel.open = button === expand;
      }
    });
  }
  retry.addEventListener("click", loadSettings);
  reset.addEventListener("click", () => {
    draft = structuredClone(saved.config);
    renderFields();
    showStatus("已撤销未保存的修改");
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy || save.disabled) return;
    const invalid = groups.flatMap(({ entries }) => entries)
      .find(({ number }) => number && !number.validity.valid);
    if (invalid) {
      search.value = invalid.visible() ? "" : invalid.configKey;
      selectCategory(invalid.group.category);
      invalid.group.panel.open = true;
      invalid.number.reportValidity();
      return;
    }

    busy = true;
    retry.hidden = true;
    showStatus("正在保存并重载插件…");
    updateActions();
    try {
      const result = await bridge.apiPost("settings", { config: draft, revision: saved.revision });
      saved = { ...saved, config: result.config, revision: result.revision };
      draft = structuredClone(saved.config);
      renderFields();
      showStatus(result.message, result.applied ? "success" : "error");
      if (result.applied) void refreshDiagnostics();
    } catch (error) {
      showStatus(`保存配置失败：${error.message}`, "error");
      retry.hidden = false;
    } finally {
      busy = false;
      updateActions();
    }
  });
}
