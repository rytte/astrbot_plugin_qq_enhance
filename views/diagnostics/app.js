const bridge = window.AstrBotPluginView;
const categoryLabels = {
  status: "状态",
  account: "账号",
  friend: "好友",
  group: "群组",
  request: "申请",
  message: "消息",
  media: "媒体",
  file: "文件",
  web: "网页阅读",
};
const riskLabels = {
  read: "读取",
  write: "写入",
  privileged: "高权限",
  destructive: "破坏性",
};
const permissionLabels = {
  member: "成员",
  astrbot_admin: "AstrBot 管理员",
  group_admin: "群管理员",
  group_owner: "群主",
};
const disabledReasonLabels = {
  pack_not_enabled: "分类未启用",
  web_reader_disabled: "网页阅读已关闭",
};
const auditResultLabels = {
  ok: "成功",
  started: "开始执行",
  confirmation_required: "等待确认",
  permission_denied: "权限不足",
  invalid_parameters: "参数无效",
  target_not_found: "目标不存在",
  capability_unavailable: "能力不可用",
  protocol_rejected: "QQ 协议拒绝",
  network_error: "网络错误",
  timeout: "超时",
  response_invalid: "响应无效",
  internal_error: "内部错误",
};

let capabilities = [];
let operationRevision = null;
let draftRevision = null;
let loadingDiagnostics = false;
let savingCapabilities = false;
const capabilityChanges = new Map();
const capabilitySave = document.getElementById("capability-save");
const capabilityDiscard = document.getElementById("capability-discard");
const capabilityDraftCount = document.getElementById("capability-draft-count");
const capabilityEditStatus = document.getElementById("capability-edit-status");
const refreshButton = document.getElementById("refresh-button");

function text(value, fallback = "—") {
  if (value === null || value === undefined || value === "") return fallback;
  return String(value);
}

function formatTime(value) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(new Date(Number(value) * 1000));
}

function makeBadge(label, tone = "") {
  const element = document.createElement("span");
  element.className = `badge ${tone}`.trim();
  element.textContent = label;
  return element;
}

function appendCell(row, value, useCode = false) {
  const cell = document.createElement("td");
  const content = useCode ? document.createElement("code") : document.createElement("span");
  content.textContent = text(value);
  cell.append(content);
  row.append(cell);
  return cell;
}

function renderSummary(data) {
  const summary = data.summary;
  const cards = [
    ["OneBot 平台", `${summary.reachable_platforms}/${summary.platforms}`, "可访问 / 已发现"],
    ["模型工具", `${summary.tools_enabled}/${summary.tools_total}`, "已启用 / 总数"],
    ["插件操作", `${summary.operations_enabled}/${summary.operations_total}`, "已启用 / 总数"],
    ["兼容实例", summary.compatible_platforms, data.contracts.map((item) => `${item.implementation} ${item.supported_versions}`).join(" / ")],
    ["待确认", summary.pending_confirmations, "当前有效操作"],
  ];
  const container = document.getElementById("summary-cards");
  container.replaceChildren();
  for (const [label, value, hint] of cards) {
    const card = document.createElement("article");
    card.className = "summary-card";
    const labelElement = document.createElement("span");
    labelElement.textContent = label;
    const valueElement = document.createElement("strong");
    valueElement.textContent = value;
    const hintElement = document.createElement("small");
    hintElement.textContent = hint;
    card.append(labelElement, valueElement, hintElement);
    container.append(card);
  }
  document.getElementById("updated-at").textContent = `更新时间 ${formatTime(data.generated_at)}`;
  document.getElementById("contract-range").textContent = data.contracts.map((item) => `${item.implementation} ${item.supported_versions}`).join(" · ");
}

function renderPlatforms(platforms) {
  const body = document.getElementById("platform-rows");
  body.replaceChildren();
  if (!platforms.length) {
    const row = document.createElement("tr");
    const cell = appendCell(row, "未发现 aiocqhttp 平台实例");
    cell.colSpan = 6;
    body.append(row);
    return;
  }
  for (const platform of platforms) {
    const row = document.createElement("tr");
    const platformCell = appendCell(row, platform.platform_id, true);
    if (!platform.selected) platformCell.append(" ", makeBadge("未选用", "warning"));

    const connectionCell = document.createElement("td");
    if (!platform.selected) connectionCell.append(makeBadge("未探测", "warning"));
    else if (platform.online === true) connectionCell.append(makeBadge("在线", "success"));
    else if (platform.reachable) connectionCell.append(makeBadge("可访问", "warning"));
    else connectionCell.append(makeBadge("不可访问", "danger"));
    row.append(connectionCell);

    appendCell(row, [platform.implementation, platform.version].filter(Boolean).join(" "));
    appendCell(row, [platform.nickname, platform.account_id].filter(Boolean).join(" / "));
    const compatibilityCell = document.createElement("td");
    if (platform.compatible === true) compatibilityCell.append(makeBadge("兼容", "success"));
    else if (platform.compatible === false) compatibilityCell.append(makeBadge("不兼容", "danger"));
    else compatibilityCell.append(makeBadge("未知", "warning"));
    row.append(compatibilityCell);
    appendCell(row, platform.errors.join("；"));
    body.append(row);
  }
}

function renderConfiguration(config) {
  const items = [
    ["绑定平台", config.platform_id || "全部 aiocqhttp"],
    ["启用分类", config.enabled_packs.length ? config.enabled_packs.join(", ") : "全部"],
    ["禁用规则数（工具或操作）", config.disabled_operations],
    ["组件语义化", config.semanticize_components ? "开启" : "关闭"],
    ["QQ 语音回退", config.enhance_voice_messages ? "开启" : "关闭"],
    ["组件防伪", config.component_spoof_protection_enabled ? "开启" : "关闭"],
    ["验证标签保存到历史", config.persist_verification_in_history ? "开启" : "关闭"],
    ["防伪类型", config.protected_types.join(", ")],
    ["戳一戳响应", config.respond_to_poke ? "开启" : "关闭"],
    ["红包响应", config.respond_to_red_packet ? "开启" : "关闭"],
    ["撤回感知", config.message_recall_mode === "context" ? "context（不唤醒模型）" : "off"],
    ["消息防抖", config.debounce_enabled ? "开启" : "关闭"],
    ["首条等待窗口", `${config.debounce_initial_window_seconds ?? 0} 秒`],
    ["后续等待窗口", `${config.debounce_followup_window_seconds ?? 0} 秒`],
    ["累计等待上限", `${config.debounce_max_wait_seconds ?? 0} 秒`],
    ["申请通知", config.request_notifications ? `开启（${config.notification_admins} 位管理员）` : "关闭"],
    ["需要确认的操作", config.confirmation_operations],
  ];
  const container = document.getElementById("config-grid");
  container.replaceChildren();
  for (const [label, value] of items) {
    const item = document.createElement("div");
    item.className = "config-item";
    const term = document.createElement("dt");
    term.textContent = label;
    const description = document.createElement("dd");
    description.textContent = text(value);
    item.append(term, description);
    container.append(item);
  }
}

function canEditCapabilities() {
  return Boolean(operationRevision) && !loadingDiagnostics && !savingCapabilities
    && (!capabilityChanges.size || draftRevision === operationRevision);
}

function showCapabilityStatus(message, error = false) {
  capabilityEditStatus.textContent = message;
  capabilityEditStatus.className = error ? "capability-edit-error" : "muted";
  capabilityEditStatus.hidden = !message;
}

function updateCapabilityActions() {
  const count = capabilityChanges.size;
  capabilitySave.disabled = !count || !canEditCapabilities();
  capabilitySave.textContent = savingCapabilities ? "正在应用…" : "保存并应用";
  capabilityDiscard.disabled = !count || savingCapabilities || loadingDiagnostics;
  capabilityDraftCount.hidden = !count;
  capabilityDraftCount.textContent = count ? `${count} 项待保存` : "";
  refreshButton.disabled = savingCapabilities || loadingDiagnostics;
}

function capabilitySwitch(item, field, label, checked, unavailable) {
  if (checked === null) {
    const placeholder = document.createElement("span");
    placeholder.className = "muted";
    placeholder.textContent = "不适用";
    return placeholder;
  }

  const control = document.createElement("span");
  control.className = "capability-control";
  if (unavailable) control.title = unavailable;
  const button = document.createElement("button");
  button.type = "button";
  button.className = "capability-switch";
  button.setAttribute("role", "switch");
  button.setAttribute("aria-label", `${item.display_name} · ${label}`);
  button.disabled = !canEditCapabilities() || Boolean(unavailable);

  const pending = document.createElement("span");
  pending.className = "capability-change";
  pending.textContent = "待保存";
  pending.title = `当前生效为${checked ? "开启" : "关闭"}`;
  let selected = capabilityChanges.get(item.operation_id)?.[field] ?? checked;
  function updateSwitch() {
    button.setAttribute("aria-checked", String(selected));
    button.textContent = selected ? "开启" : "关闭";
    pending.hidden = selected === checked;
  }

  button.addEventListener("click", () => {
    selected = !selected;
    if (!capabilityChanges.size) draftRevision = operationRevision;
    const switches = capabilityChanges.get(item.operation_id) || {};
    if (selected === checked) delete switches[field];
    else switches[field] = selected;
    if (Object.keys(switches).length) capabilityChanges.set(item.operation_id, switches);
    else capabilityChanges.delete(item.operation_id);
    updateSwitch();
    showCapabilityStatus("");
    updateCapabilityActions();
  });
  updateSwitch();
  control.append(button, pending);
  return control;
}

function unsupportedNotice(item) {
  const state = document.createElement("span");
  state.className = "capability-note capability-unsupported";
  state.textContent = "上游不支持";
  state.title = item.platforms.map((platform) =>
    `${platform.platform_id}: ${platform.supported === true ? "支持" : platform.supported === false ? "不支持" : "待验证"}${platform.reason ? `；${platform.reason}` : ""}${platform.limitations.length ? `；${platform.limitations.join("；")}` : ""}`
  ).join("；");
  return state;
}

function renderCapabilities() {
  const query = document.getElementById("capability-search").value.trim().toLowerCase();
  const category = document.getElementById("category-filter").value;
  const status = document.getElementById("status-filter").value;
  const filtered = capabilities.filter((item) => {
    const matchesQuery = !query || [
      item.operation_id,
      item.display_name,
      item.category,
    ].some((value) => String(value).toLowerCase().includes(query));
    const matchesCategory = !category || item.category === category;
    const matchesStatus = !status || (status === "enabled" ? item.enabled : !item.enabled);
    return matchesQuery && matchesCategory && matchesStatus;
  });
  const body = document.getElementById("capability-rows");
  body.replaceChildren();
  for (const item of filtered) {
    const row = document.createElement("tr");
    appendCell(row, categoryLabels[item.category] || item.category);
    appendCell(row, item.operation_id, true);
    appendCell(row, item.display_name);
    const riskCell = document.createElement("td");
    const riskTone = item.risk === "read" ? "success" : item.risk === "destructive" ? "danger" : "warning";
    riskCell.append(makeBadge(riskLabels[item.risk] || item.risk, riskTone));
    row.append(riskCell);
    appendCell(row, permissionLabels[item.permission] || item.permission);
    const modelCell = document.createElement("td");
    const model = document.createElement("div");
    model.className = "capability-model";
    const webReaderDisabled = item.disabled_reason === "web_reader_disabled"
      ? "请先在 AstrBot 插件设置中启用网页阅读" : "";
    model.append(
      capabilitySwitch(item, "model_enabled", "状态", item.configured, webReaderDisabled),
    );
    if (item.supported === false) model.append(unsupportedNotice(item));
    const disabledReason = disabledReasonLabels[item.disabled_reason];
    if (disabledReason) {
      const reason = document.createElement("span");
      reason.className = "capability-note muted";
      reason.textContent = disabledReason;
      model.append(reason);
    }
    modelCell.append(model);
    const confirmationCell = document.createElement("td");
    confirmationCell.append(
      capabilitySwitch(item, "confirmation_required", "二次确认", item.confirmation_required),
    );
    row.append(modelCell, confirmationCell);
    body.append(row);
  }
  if (!filtered.length) {
    const row = document.createElement("tr");
    const cell = appendCell(row, "没有符合筛选条件的操作");
    cell.colSpan = 7;
    body.append(row);
  }
  document.getElementById("capability-count").textContent = `显示 ${filtered.length} / ${capabilities.length} 项操作`;
  updateCapabilityActions();
}

function renderRecords(data) {
  const pendingList = document.getElementById("pending-list");
  pendingList.replaceChildren();
  if (!data.pending_confirmations.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "当前没有待确认操作";
    pendingList.append(empty);
  }
  for (const item of data.pending_confirmations) {
    const record = document.createElement("article");
    record.className = "record";
    const top = document.createElement("div");
    top.className = "record-topline";
    const operation = document.createElement("code");
    operation.textContent = item.operation_id;
    top.append(operation, makeBadge(`${item.remaining_seconds} 秒`, "warning"));
    const detail = document.createElement("p");
    detail.textContent = `${item.summary} · 调用者 ${item.caller_id} · ${formatTime(item.created_at)}`;
    record.append(top, detail);
    pendingList.append(record);
  }

  const auditList = document.getElementById("audit-list");
  auditList.replaceChildren();
  if (!data.audits.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "暂无审计记录";
    auditList.append(empty);
  }
  for (const item of data.audits) {
    const record = document.createElement("article");
    record.className = "record";
    const top = document.createElement("div");
    top.className = "record-topline";
    const operation = document.createElement("code");
    operation.textContent = item.operation_id;
    let tone = "danger";
    if (item.result_code === "ok") tone = "success";
    else if (item.result_code === "started") tone = "";
    else if (item.result_code === "confirmation_required") tone = "warning";
    top.append(
      operation,
      makeBadge(auditResultLabels[item.result_code] || item.result_code, tone),
    );
    const detail = document.createElement("p");
    const target = item.target_id ? `${item.target_kind} ${item.target_id}` : item.target_kind;
    detail.textContent = `${formatTime(item.created_at)} · 调用者 ${item.caller_id} · ${target} · ${item.duration_ms} ms`;
    record.append(top, detail);
    auditList.append(record);
  }
}

function renderCategoryFilter(items) {
  const select = document.getElementById("category-filter");
  const currentValue = select.value;
  select.replaceChildren(new Option("全部分类", ""));
  for (const category of [...new Set(items.map((item) => item.category))].sort()) {
    select.append(new Option(categoryLabels[category] || category, category));
  }
  select.value = currentValue;
}

async function loadDiagnostics() {
  const notice = document.getElementById("notice");
  loadingDiagnostics = true;
  refreshButton.textContent = "加载中";
  notice.hidden = true;
  renderCapabilities();
  try {
    if (!bridge) {
      throw new Error("AstrBot 未初始化插件视图");
    }
    await bridge.ready();
    const data = await bridge.apiGet("diagnostics");
    capabilities = data.capabilities;
    operationRevision = data.operation_settings_revision ?? null;
    if (capabilityChanges.size && draftRevision !== operationRevision) {
      showCapabilityStatus("能力配置已变更，请撤销未保存的修改后重新编辑。", true);
    }
    renderSummary(data);
    renderPlatforms(data.platforms);
    renderConfiguration(data.configuration);
    renderCategoryFilter(capabilities);
    renderRecords(data);
    if (data.warnings.length) {
      notice.className = "notice";
      notice.textContent = data.warnings.join("；");
      notice.hidden = false;
    }
  } catch (error) {
    operationRevision = null;
    notice.className = "notice error";
    notice.textContent = `加载诊断数据失败：${error instanceof Error ? error.message : String(error)}`;
    notice.hidden = false;
  } finally {
    loadingDiagnostics = false;
    refreshButton.textContent = "刷新";
    renderCapabilities();
  }
}

async function saveCapabilities() {
  if (!canEditCapabilities() || !capabilityChanges.size) return;
  savingCapabilities = true;
  showCapabilityStatus("正在保存并重载插件…");
  renderCapabilities();
  try {
    const result = await bridge.apiPost("operation-settings", {
      revision: draftRevision,
      changes: Object.fromEntries(capabilityChanges),
    });
    capabilityChanges.clear();
    operationRevision = null;
    showCapabilityStatus(result.message, !result.applied);
    if (result.applied) await loadDiagnostics();
  } catch (error) {
    showCapabilityStatus(`保存能力配置失败：${error instanceof Error ? error.message : String(error)}`, true);
  } finally {
    savingCapabilities = false;
    renderCapabilities();
  }
}

refreshButton.addEventListener("click", loadDiagnostics);
capabilitySave.addEventListener("click", saveCapabilities);
capabilityDiscard.addEventListener("click", () => {
  capabilityChanges.clear();
  showCapabilityStatus("");
  renderCapabilities();
});
document.getElementById("capability-search").addEventListener("input", renderCapabilities);
document.getElementById("category-filter").addEventListener("change", renderCapabilities);
document.getElementById("status-filter").addEventListener("change", renderCapabilities);

await loadDiagnostics();
