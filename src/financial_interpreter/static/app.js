const state = { transactions: [], selected: new Set(), selectedFiles: [], reconciliationFile: null, reconciliation: null, transactionDetail: null, reviewScrollY: null, reviewSearch: "", reviewUnclassifiedOnly: false, reviewExpenseFilter: "", reviewTransactionFilter: "", reviewSubcategoryFilter: "", reviewAccountFilter: "", reviewSourceFilter: "", reviewStatusFilter: "", sheetsMode: "sync", exportPreview: null, rulesSearch: "", editingRuleId: null, exclusionRules: [], systemExclusionRules: [], editingExclusionRuleId: null, rulesMode: "classification", toastTimeout: null, categoryCatalog: {}, rules: [], manualTemplates: [], accounts: [], settings: [], analysis: null, analysisMode: "expenses", analysisCompare: false, analysisChartMode: "bars", analysisSections: { summary: true, planning: true, revenue: true, investments: true, categories: true, subcategories: true, timeline: true, offenders: true }, classificationSelectedId: null, classificationStep: "transaction", classificationView: "standard", activeSubcategoryExpense: null, sortOrder: "desc", sheetsConfigured: false, pluggyConfigured: false };
const $ = (selector) => document.querySelector(selector);
const REVIEW_PERIOD_STORAGE_KEY = "financial-interpreter-review-period";

function today() {
  const value = new Date();
  return `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, "0")}-${String(value.getDate()).padStart(2, "0")}`;
}

function yearStart() {
  const value = new Date();
  return `${value.getFullYear()}-01-01`;
}

function saveReviewPeriod() {
  const start = $("#startDate").value;
  const end = $("#endDate").value;
  if (!start || !end || start > end) return;
  try { window.localStorage.setItem(REVIEW_PERIOD_STORAGE_KEY, JSON.stringify({ start, end })); }
  catch (_error) { /* O período continua válido durante esta sessão. */ }
}

function restoreReviewPeriod() {
  try {
    const period = JSON.parse(window.localStorage.getItem(REVIEW_PERIOD_STORAGE_KEY) || "{}");
    if (/^\d{4}-\d{2}-\d{2}$/.test(period.start) && /^\d{4}-\d{2}-\d{2}$/.test(period.end) && period.start <= period.end) {
      $("#startDate").value = period.start;
      $("#endDate").value = period.end;
    }
  } catch (_error) { /* Mantém o período padrão quando o valor salvo for inválido. */ }
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>'"]/g, (char) => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;","\"":"&quot;"}[char]));
}

function amount(value, currency = "BRL") {
  const numeric = Number(value);
  try {
    return new Intl.NumberFormat("pt-BR", { style: "currency", currency: String(currency || "BRL").toUpperCase() }).format(numeric);
  } catch (_error) {
    return `${numeric.toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ${currency || ""}`.trim();
  }
}

function originalAmount(item) {
  return amount(item.original_amount ?? item.amount, item.original_currency || item.currency);
}

function convertedAmount(item) {
  if (item.original_amount === null || item.original_amount === undefined) return "";
  const originalCurrency = item.original_currency || item.currency;
  if (Number(item.original_amount) === Number(item.amount) && originalCurrency === item.currency) return "";
  return amount(item.amount, item.currency);
}

function transactionAmountMarkup(item) {
  const converted = convertedAmount(item);
  return `${originalAmount(item)}${converted ? `<small class="amount-original-note">${escapeHtml(converted)} na moeda da conta</small>` : ""}`;
}

function showMessage(message, error = false) {
  const node = $("#message");
  node.textContent = message || "";
  node.classList.toggle("error", error);
  $("#lastAction").textContent = message || "Pronto para começar";
  const toast = $("#toast");
  clearTimeout(state.toastTimeout);
  if (!message) {
    toast.className = "toast";
    return;
  }
  toast.textContent = message;
  toast.className = `toast visible ${error ? "error" : "success"}`;
  state.toastTimeout = setTimeout(() => { toast.className = "toast"; }, 4200);
}

async function request(path, options = {}) {
  if (document.querySelector('meta[name="financial-api-base"]') && !window.financialApiFetch) {
    throw new Error("A sessão remota ainda não está pronta. Entre novamente para continuar.");
  }
  const headers = { ...(options.headers || {}) };
  if (!(options.body instanceof FormData)) headers["Content-Type"] = "application/json";
  const response = await (window.financialApiFetch || fetch)(path, { ...options, headers });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = body.detail;
    const message = Array.isArray(detail)
      ? detail.map((item) => item.msg || item.message || JSON.stringify(item)).join("; ")
      : (detail && typeof detail === "object" ? detail.message || JSON.stringify(detail) : detail);
    throw new Error(message || "Não foi possível completar a operação");
  }
  return body;
}

function sortedTransactions() {
  const direction = state.sortOrder === "asc" ? 1 : -1;
  return [...state.transactions].sort((left, right) => {
    const dateOrder = left.date.localeCompare(right.date) * direction;
    if (dateOrder) return dateOrder;
    const leftTime = left.occurred_at || left.source_created_at || left.source_updated_at || left.date;
    const rightTime = right.occurred_at || right.source_created_at || right.source_updated_at || right.date;
    const timeOrder = String(leftTime).localeCompare(String(rightTime)) * direction;
    return timeOrder || left.id.localeCompare(right.id) * direction;
  });
}

function normalizedSearch(value) {
  return String(value || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLocaleLowerCase("pt-BR");
}

function visibleTransactions() {
  const query = normalizedSearch(state.reviewSearch);
  return sortedTransactions().filter((item) => {
    const matchesSearch = !query || [item.description, item.payer_name, item.receiver_name]
      .some((value) => normalizedSearch(value).includes(query));
    const isFullyClassified = Boolean(
      item.expense_category && item.transaction_category && item.transaction_subcategory
    );
    const matchesClassificationFilter = !state.reviewUnclassifiedOnly || (!item.excluded && !isFullyClassified);
    const matchesExpense = !state.reviewExpenseFilter || item.expense_category === state.reviewExpenseFilter;
    const matchesTransaction = !state.reviewTransactionFilter || item.transaction_category === state.reviewTransactionFilter;
    const matchesSubcategory = !state.reviewSubcategoryFilter || item.transaction_subcategory === state.reviewSubcategoryFilter;
    const matchesAccount = !state.reviewAccountFilter || item.account_id === state.reviewAccountFilter;
    const matchesSource = !state.reviewSourceFilter || item.source === state.reviewSourceFilter;
    const matchesStatus = !state.reviewStatusFilter || item.status === state.reviewStatusFilter;
    return matchesSearch && matchesClassificationFilter && matchesExpense && matchesTransaction
      && matchesSubcategory && matchesAccount && matchesSource && matchesStatus;
  });
}

function reviewFilterOptions(values, selected, allLabel) {
  const sorted = [...new Set(values.filter(Boolean))].sort((left, right) => left.localeCompare(right, "pt-BR"));
  return `<option value="">${escapeHtml(allLabel)}</option>${sorted.map((value) => `<option value="${escapeHtml(value)}" ${value === selected ? "selected" : ""}>${escapeHtml(value)}</option>`).join("")}`;
}

function renderReviewFilters() {
  const catalog = state.categoryCatalog;
  const expenses = Object.keys(catalog);
  const transactions = Object.values(catalog).flatMap((groups) => Object.keys(groups));
  const subcategories = Object.values(catalog).flatMap((groups) => Object.values(groups).flat());
  const knownAccounts = state.accounts.map((account) => account.account_id);
  const accountOptions = [...new Set([...knownAccounts, ...state.transactions.map((item) => item.account_id).filter(Boolean)])]
    .sort((left, right) => accountLabel({ account_id: left }).localeCompare(accountLabel({ account_id: right }), "pt-BR"));
  const accountSelect = $("#reviewAccountFilter");
  $("#reviewExpenseFilter").innerHTML = reviewFilterOptions(expenses, state.reviewExpenseFilter, "Todos os grupos");
  $("#reviewTransactionFilter").innerHTML = reviewFilterOptions(transactions, state.reviewTransactionFilter, "Todas as categorias");
  $("#reviewSubcategoryFilter").innerHTML = reviewFilterOptions(subcategories, state.reviewSubcategoryFilter, "Todas as subcategorias");
  accountSelect.innerHTML = `<option value="">Todas as contas</option>${accountOptions.map((id) => `<option value="${escapeHtml(id)}" ${id === state.reviewAccountFilter ? "selected" : ""}>${escapeHtml(accountLabel({ account_id: id }))}</option>`).join("")}`;
  $("#reviewSourceFilter").innerHTML = reviewFilterOptions(state.transactions.map((item) => item.source), state.reviewSourceFilter, "Todas as fontes");
  $("#reviewStatusFilter").innerHTML = reviewFilterOptions(state.transactions.map((item) => item.status), state.reviewStatusFilter, "Todos os status");
}

function transactionLabel(item) {
  return `${displayDate(item.date)} — ${transactionDisplayName(item)}`;
}

function transactionDisplayName(item) {
  const description = item.description || "Sem descrição";
  const normalizedDescription = normalizedSearch(description);
  if (!normalizedDescription.includes("pix")) return description;
  const isIncoming = Number(item.amount) >= 0;
  const counterparty = isIncoming ? item.payer_name : item.receiver_name;
  if (!counterparty || normalizedDescription.includes(normalizedSearch(counterparty))) return description;
  return `${description} ${isIncoming ? "de" : "para"} ${counterparty}`;
}

function displayDate(value) {
  const text = String(value ?? "");
  const match = text.match(/^(\d{4})-(\d{2})-(\d{2})/);
  return match ? `${match[3]}/${match[2]}/${match[1]}` : text;
}

function displayTime(value) {
  const match = String(value || "").match(/T(\d{2}:\d{2})/);
  return match ? match[1] : "";
}

function accountLabel(item) {
  const account = state.accounts.find((candidate) => candidate.account_id === item.account_id);
  const known = account?.alias || account?.marketing_name || account?.api_name || account?.institution;
  if (known) return known;
  return /^[0-9a-f]{8}-[0-9a-f-]{27,}$/i.test(String(item.account_id || "")) ? "Conta sem nome" : (item.account_id || "Conta sem nome");
}

function classificationPath(item) {
  const values = [item.expense_category, item.transaction_category, item.transaction_subcategory].filter(Boolean);
  return values.length ? values.join(" › ") : "Ainda não classificada";
}

function isUnclassifiedExcluded(item) {
  return item.excluded && !(item.expense_category && item.transaction_category && item.transaction_subcategory);
}

function renderSummary() {
  $("#countTotal").textContent = state.transactions.length;
  $("#countPending").textContent = state.transactions.filter((item) => (
    !item.excluded
    && !["rule", "system"].includes(item.classification_origin)
    && !(item.classification_origin === "manual" && item.expense_category && item.transaction_category && item.transaction_subcategory)
  )).length;
  $("#countExportable").textContent = state.transactions.filter((item) => item.exportable).length;
  $("#selectionCount").textContent = state.selected.size;
  $(".review-toolbar").hidden = state.selected.size === 0;
  $("#joinBtn").classList.toggle("needs-selection", state.selected.size < 2);
  $("#splitBtn").classList.toggle("needs-selection", state.selected.size !== 1);
}

function renderTable() {
  const body = $("#transactionsBody");
  const transactions = visibleTransactions();
  const sheetSyncLabels = {
    synced: "Sheets: sincronizada",
    needs_update: "Sheets: atualização pendente",
    not_exported: "Sheets: não exportada",
  };
  $("#emptyState").style.display = transactions.length ? "none" : "block";
  body.innerHTML = transactions.map((item) => {
    const smart = item.smart_suggestions?.[0];
    const smartPath = smart ? [smart.expense_category, smart.transaction_category, smart.transaction_subcategory].join(" › ") : "";
    const categoryContent = isUnclassifiedExcluded(item)
      ? '<span class="excluded-category-warning">Desconsiderada sem classificação</span>'
      : `<span class="readonly-category">${escapeHtml(classificationPath(item))}</span>${smart ? `<small class="smart-suggestion">Sugestão local: ${escapeHtml(smartPath)}</small>` : ""}`;
    return `
    <tr>
      <td><input class="row-check" type="checkbox" data-id="${escapeHtml(item.id)}" ${state.selected.has(item.id) ? "checked" : ""} /></td>
      <td>${escapeHtml(displayDate(item.date))}${displayTime(item.occurred_at) ? `<div class="muted">${escapeHtml(displayTime(item.occurred_at))}</div>` : ""}</td>
      <td><button class="transaction-link" type="button" data-open-transaction="${escapeHtml(item.id)}">${escapeHtml(transactionDisplayName(item))}</button><div class="muted">${escapeHtml(item.source)}</div></td>
      <td>${escapeHtml(accountLabel(item))}</td>
      <td><div class="category-cell">${categoryContent}</div></td>
      <td class="amount ${Number(item.amount) >= 0 ? "credit" : ""}">${transactionAmountMarkup(item)}</td>
      <td><div class="transaction-status"><span class="badge ${escapeHtml(item.status)}">${escapeHtml(item.status)}</span><small class="sheet-sync-state ${escapeHtml(item.sheet_sync_status || "not_exported")}">${escapeHtml(sheetSyncLabels[item.sheet_sync_status] || sheetSyncLabels.not_exported)}</small></div></td>
      <td><button class="row-action" data-toggle-excluded-id="${escapeHtml(item.id)}" data-excluded="${item.excluded}">${item.excluded ? "Reconsiderar" : "Desconsiderar"}</button></td>
    </tr>`;
  }).join("");
  body.querySelectorAll(".row-check").forEach((checkbox) => checkbox.addEventListener("change", (event) => {
    const id = event.target.dataset.id;
    event.target.checked ? state.selected.add(id) : state.selected.delete(id);
    renderSummary();
  }));
  body.querySelectorAll("[data-toggle-excluded-id]").forEach((button) => button.addEventListener("click", async (event) => {
    const target = event.currentTarget;
    const id = target.dataset.toggleExcludedId;
    const excluded = target.dataset.excluded === "true";
    try { await request(`/api/transactions/${id}/${excluded ? "restore" : "exclude"}`, { method: "POST" }); state.selected.delete(id); await loadTransactions({ includeSuggestions: false }); showMessage(excluded ? "Transação considerada novamente." : "Transação desconsiderada da exportação."); }
    catch (error) { showMessage(error.message, true); }
  }));
  body.querySelectorAll("[data-open-transaction]").forEach((button) => button.addEventListener("click", () => openTransactionDetail(button.dataset.openTransaction)));
}

const detailFieldLabels = {
  external_id: "ID externo", occurred_at: "Data e hora original", source_created_at: "Criada na origem",
  source_updated_at: "Atualizada na origem", source_category: "Categoria da Pluggy",
  original_amount: "Valor original", original_currency: "Moeda original",
  source_category_id: "ID da categoria Pluggy", provider_code: "Código do provedor",
  provider_id: "ID do provedor", operation_type: "Tipo de operação",
  operation_type_additional_info: "Detalhes da operação", payment_method: "Forma de pagamento",
  payer_name: "Pagador", receiver_name: "Recebedor", merchant_name: "Estabelecimento",
  merchant_business_name: "Razão social", merchant_cnpj: "CNPJ", merchant_category: "Categoria do estabelecimento",
  installment_number: "Parcela", total_installments: "Total de parcelas", total_amount: "Valor total",
  purchase_date: "Data da compra", kind: "Tipo interno", status: "Status", currency: "Moeda",
  classification_origin: "Origem da classificação", parent_id: "Transação pai", superseded_by: "Substituída por",
  account_id: "ID técnico da conta", id: "ID local", source: "Fonte",
};

function detailAccountLabel(data) {
  const account = data.account || {};
  return account.alias || account.marketing_name || account.api_name || account.institution || accountLabel(data.transaction);
}

function confidenceLabel(value) {
  return { high: "Alta confiança", medium: "Confiança média", low: "Baixa confiança" }[value] || value;
}

function renderDetailSelectors(transaction) {
  const expenseSelect = $("#detailExpenseCategory");
  const transactionSelect = $("#detailTransactionCategory");
  const subcategorySelect = $("#detailTransactionSubcategory");
  const hasClassification = Boolean(
    transaction.expense_category || transaction.transaction_category || transaction.transaction_subcategory
  );
  // A compra não fica classificada até a usuária salvar: este é apenas o ponto
  // de partida mais útil para uma saída ainda sem categorização.
  const defaultClassification = !hasClassification && Number(transaction.amount) < 0
    ? {
        expense_category: "Despesas adicionais",
        transaction_category: "Outros",
        transaction_subcategory: "Compras gerais",
      }
    : transaction;
  const expenseNames = Object.keys(state.categoryCatalog);
  expenseSelect.innerHTML = `<option value="">Selecione…</option>${expenseNames.map((name) => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`).join("")}`;
  expenseSelect.value = defaultClassification.expense_category || "";
  const categories = Object.keys(state.categoryCatalog[expenseSelect.value] || {});
  transactionSelect.innerHTML = `<option value="">Selecione…</option>${categories.map((name) => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`).join("")}`;
  transactionSelect.value = categories.includes(defaultClassification.transaction_category) ? defaultClassification.transaction_category : "";
  const subcategories = state.categoryCatalog[expenseSelect.value]?.[transactionSelect.value] || [];
  subcategorySelect.innerHTML = `<option value="">Selecione…</option>${subcategories.map((name) => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`).join("")}`;
  subcategorySelect.value = subcategories.includes(defaultClassification.transaction_subcategory) ? defaultClassification.transaction_subcategory : "";
}

function updateDetailTransactionCategories() {
  const expense = $("#detailExpenseCategory").value;
  const categories = Object.keys(state.categoryCatalog[expense] || {});
  $("#detailTransactionCategory").innerHTML = `<option value="">Selecione…</option>${categories.map((name) => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`).join("")}`;
  updateDetailSubcategories();
}

function updateDetailSubcategories() {
  const subcategories = state.categoryCatalog[$("#detailExpenseCategory").value]?.[$("#detailTransactionCategory").value] || [];
  $("#detailTransactionSubcategory").innerHTML = `<option value="">Selecione…</option>${subcategories.map((name) => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`).join("")}`;
}

function prepareDetailRuleBuilder(transaction) {
  const values = {
    expense_category: transaction.expense_category,
    transaction_category: transaction.transaction_category,
    transaction_subcategory: transaction.transaction_subcategory,
  };
  $("#detailRuleName").value = transaction.description ? `Classificar ${transaction.description}` : "Nova regra";
  renderRuleConditions("detailRuleConditions", [{ match_type: "contains", pattern: transaction.description || "" }]);
  initializeRuleSelectors("detailRule", values);
}

function renderTransactionDetail() {
  const data = state.transactionDetail;
  if (!data) return;
  const item = data.transaction;
  $("#detailDate").textContent = `${displayDate(item.date)}${item.occurred_at ? ` · ${item.occurred_at}` : ""}`;
  $("#detailDescription").textContent = transactionDisplayName(item);
  $("#detailAccount").textContent = detailAccountLabel(data);
  $("#detailAmount").textContent = originalAmount(item);
  const detailConverted = $("#detailConvertedAmount");
  const converted = convertedAmount(item);
  detailConverted.textContent = converted ? `${converted} na moeda da conta` : "";
  detailConverted.hidden = !converted;
  $("#detailAmount").classList.toggle("credit", Number(item.amount) >= 0);
  $("#detailSourceBadge").textContent = item.source === "pluggy_api" ? "Pluggy API" : item.source;
  $("#detailExcludeBtn").textContent = item.excluded ? "Reconsiderar" : "Desconsiderar";
  $("#detailExcludeBtn").classList.toggle("danger", !item.excluded);
  renderDetailSelectors(item);
  prepareDetailRuleBuilder(item);

  $("#detailSuggestions").innerHTML = data.suggestions?.length ? data.suggestions.map((suggestion, index) => {
    const path = [suggestion.expense_category, suggestion.transaction_category, suggestion.transaction_subcategory].join(" › ");
    const reasons = suggestion.reasons?.join("; ") || "sem evidência suficiente";
    return `<article class="suggestion-card"><div><span class="suggestion-confidence">${escapeHtml(confidenceLabel(suggestion.confidence))}</span><strong>${escapeHtml(path)}</strong><small>${escapeHtml(reasons)}${suggestion.evidence_count ? ` · ${suggestion.evidence_count} exemplo(s) seu(s)` : ""}</small></div><button class="button secondary" type="button" data-apply-suggestion="${index}">Usar sugestão</button></article>`;
  }).join("") : `<div class="classification-empty">Ainda não há histórico ou sinais suficientes para sugerir uma categoria.</div>`;
  $("#detailSuggestions").querySelectorAll("[data-apply-suggestion]").forEach((button) => button.addEventListener("click", () => applyDetailSuggestion(Number(button.dataset.applySuggestion))));

  $("#detailTagsInput").value = (item.tags || []).join(", ");
  $("#detailTagChips").innerHTML = item.tags?.length ? item.tags.map((tag) => `<span class="tag-chip">#${escapeHtml(tag)}</span>`).join("") : `<span class="muted">Nenhuma tag adicionada.</span>`;

  const hidden = new Set(["description", "date", "amount", "expense_category", "transaction_category", "transaction_subcategory", "raw", "tags", "exportable", "smart_suggestions", "excluded"]);
  const fields = Object.entries(item).filter(([key, value]) => !hidden.has(key) && value !== null && value !== "" && value !== false);
  $("#detailFields").innerHTML = fields.map(([key, value]) => `<div class="detail-field"><dt>${escapeHtml(detailFieldLabels[key] || key.replaceAll("_", " "))}</dt><dd>${escapeHtml(typeof value === "boolean" ? (value ? "Sim" : "Não") : value)}</dd></div>`).join("");
  $("#detailRaw").textContent = JSON.stringify({ transaction: item.raw || {}, account: data.account?.raw || {} }, null, 2);

  const parent = data.related?.parent;
  const children = data.related?.children || [];
  const related = [parent, ...children].filter(Boolean);
  const relatedTitle = $("#detailRelatedTitle");
  const relatedContext = $("#detailRelatedContext");
  if (children.length) {
    const isJoin = item.kind === "consolidated";
    relatedTitle.textContent = isJoin ? "Transações originais da junção" : "Partes geradas pela separação";
    const relatedTotal = children.reduce((total, child) => total + Number(child.amount || 0), 0);
    relatedContext.textContent = `${children.length} lançamento${children.length === 1 ? "" : "s"} · ${amount(relatedTotal)}`;
  } else if (parent) {
    const isJoinChild = parent.kind === "consolidated";
    relatedTitle.textContent = isJoinChild ? "Junção que inclui esta transação" : "Transação original da separação";
    relatedContext.textContent = "Abrir lançamento";
  } else {
    relatedTitle.textContent = "Transações relacionadas";
    relatedContext.textContent = "";
  }
  $("#detailRelated").innerHTML = related.length ? related.map((relatedItem) => `<button class="related-item" type="button" data-related-id="${escapeHtml(relatedItem.id)}"><strong>${escapeHtml(relatedItem.description)}</strong><small>${displayDate(relatedItem.date)} · ${amount(relatedItem.amount)} · ${escapeHtml(relatedItem.status)}</small></button>`).join("") : `<span class="muted">Esta transação não foi juntada ou separada.</span>`;
  $("#detailRelated").querySelectorAll("[data-related-id]").forEach((button) => button.addEventListener("click", () => openTransactionDetail(button.dataset.relatedId)));
}

async function openTransactionDetail(transactionId, { preserveScroll = false } = {}) {
  const detailScrollY = preserveScroll ? window.scrollY : null;
  if (!$("#reviewView").hidden) state.reviewScrollY = window.scrollY;
  state.transactionDetail = null;
  setView("detail");
  if (!preserveScroll) window.scrollTo({ top: 0, behavior: "auto" });
  $("#detailDescription").textContent = "Carregando transação…";
  $("#detailFeedback").textContent = "";
  try {
    state.transactionDetail = await request(`/api/transactions/${transactionId}`);
    renderTransactionDetail();
    if (detailScrollY !== null) requestAnimationFrame(() => window.scrollTo({ top: detailScrollY, behavior: "auto" }));
  } catch (error) {
    $("#detailFeedback").textContent = `Não foi possível abrir a transação: ${error.message}`;
    $("#detailFeedback").classList.add("error");
  }
}

function returnToReview() {
  setView("review");
  const scrollY = state.reviewScrollY;
  state.reviewScrollY = null;
  if (scrollY === null) return;
  requestAnimationFrame(() => window.scrollTo({ top: scrollY, behavior: "auto" }));
}

async function saveDetailClassification(event) {
  event.preventDefault();
  const item = state.transactionDetail?.transaction;
  if (!item) return;
  const payload = {
    expense_category: $("#detailExpenseCategory").value,
    transaction_category: $("#detailTransactionCategory").value,
    transaction_subcategory: $("#detailTransactionSubcategory").value,
  };
  if (Object.values(payload).some((value) => !value)) { showDetailFeedback("Escolha os três níveis da categoria.", true); return; }
  const button = $("#detailClassifyBtn");
  button.disabled = true;
  try {
    await request(`/api/transactions/${item.id}/classification`, { method: "POST", body: JSON.stringify(payload) });
    await loadTransactions({ includeSuggestions: false });
    await openTransactionDetail(item.id, { preserveScroll: true });
    showDetailFeedback("Classificação salva. Ela já será usada nas próximas sugestões.");
  } catch (error) { showDetailFeedback(`Não foi possível classificar: ${error.message}`, true); }
  finally { button.disabled = false; }
}

async function applyDetailSuggestion(index) {
  const suggestion = state.transactionDetail?.suggestions?.[index];
  const item = state.transactionDetail?.transaction;
  if (!suggestion || !item) return;
  try {
    await request(`/api/transactions/${item.id}/classification`, { method: "POST", body: JSON.stringify(suggestion) });
    await loadTransactions({ includeSuggestions: false });
    await openTransactionDetail(item.id, { preserveScroll: true });
    showDetailFeedback("Sugestão aplicada e incorporada ao seu histórico de classificação.");
  } catch (error) { showDetailFeedback(`Não foi possível aplicar a sugestão: ${error.message}`, true); }
}

async function saveDetailTags(event) {
  event.preventDefault();
  const item = state.transactionDetail?.transaction;
  if (!item) return;
  const tags = $("#detailTagsInput").value.split(",").map((tag) => tag.trim()).filter(Boolean);
  const button = $("#detailTagsBtn");
  button.disabled = true;
  try {
    await request(`/api/transactions/${item.id}/tags`, { method: "PUT", body: JSON.stringify({ tags }) });
    await openTransactionDetail(item.id, { preserveScroll: true });
    showDetailFeedback("Tags salvas.");
  } catch (error) { showDetailFeedback(`Não foi possível salvar as tags: ${error.message}`, true); }
  finally { button.disabled = false; }
}

function showDetailFeedback(message, error = false) {
  const node = $("#detailFeedback");
  node.textContent = message;
  node.classList.toggle("error", error);
  showMessage(message, error);
}

function isoDateFromLocal(value) {
  return `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, "0")}-${String(value.getDate()).padStart(2, "0")}`;
}

function shiftIsoDate(value, days) {
  const dateValue = new Date(`${value}T12:00:00`);
  dateValue.setDate(dateValue.getDate() + days);
  return isoDateFromLocal(dateValue);
}

function setPreviousAnalysisPeriod() {
  const start = $("#startDate").value;
  const end = $("#endDate").value;
  if (!start || !end) return;
  const startValue = new Date(`${start}T12:00:00`);
  const endValue = new Date(`${end}T12:00:00`);
  const days = Math.max(1, Math.round((endValue - startValue) / 86400000) + 1);
  const comparisonEnd = shiftIsoDate(start, -1);
  $("#analysisCompareEnd").value = comparisonEnd;
  $("#analysisCompareStart").value = shiftIsoDate(comparisonEnd, -(days - 1));
}

function analysisPercent(current, previous) {
  if (previous === 0) return current === 0 ? "0%" : "novo";
  return `${Math.round(((current - previous) / Math.abs(previous)) * 100)}%`;
}

function renderAnalysisDelta(selector, currentValue, comparisonValue, kind) {
  const node = $(selector);
  if (!node) return;
  node.className = "analysis-delta";
  if (!state.analysisCompare || comparisonValue === undefined || comparisonValue === null) {
    node.textContent = "No período selecionado";
    return;
  }
  const current = Number(currentValue || 0);
  const previous = Number(comparisonValue || 0);
  const delta = current - previous;
  const sign = delta > 0 ? "+" : "";
  node.textContent = `${sign}${amount(delta)} · ${analysisPercent(current, previous)}`;
  const positiveIsGood = kind !== "expense";
  const isGood = delta === 0 || (delta > 0) === positiveIsGood;
  node.classList.add(isGood ? "good" : "bad");
}

function colorForChart(index) {
  return `var(--color-chart-series-${(index % 8) + 1})`;
}

function comparisonRowsByName(rows) {
  return new Map((rows || []).map((row) => [row.name, row]));
}

function renderRankingChart(selector, rows, comparisonRows, mode, emptyLabel = "Nenhum gasto categorizado neste período.") {
  const root = $(selector);
  const visibleRows = (rows || []).slice(0, 8);
  if (!visibleRows.length) {
    root.innerHTML = `<div class="analysis-empty">${escapeHtml(emptyLabel)}</div>`;
    return;
  }
  const total = visibleRows.reduce((sum, row) => sum + Number(row.amount || 0), 0);
  const comparison = comparisonRowsByName(comparisonRows);
  if (mode === "donut") {
    let cursor = 0;
    const segments = visibleRows.map((row, index) => {
      const start = cursor;
      cursor += Number(row.amount || 0) / Math.max(total, 0.01) * 100;
      return `${colorForChart(index)} ${start}% ${cursor}%`;
    });
    root.innerHTML = `<div class="donut-layout"><div class="analysis-donut" style="background: conic-gradient(${segments.join(", ")})"><div><strong>${amount(total)}</strong><span>total</span></div></div><div class="donut-legend">${visibleRows.map((row, index) => { const old = comparison.get(row.name); return `<div class="donut-legend-row"><i style="background:${colorForChart(index)}"></i><span>${escapeHtml(row.name)}</span><strong>${row.share}%</strong>${old ? `<small>${amount(old.amount)} antes</small>` : ""}</div>`; }).join("")}</div></div>`;
    return;
  }
  const max = Math.max(...visibleRows.map((row) => Number(row.amount || 0)), 0.01);
  root.innerHTML = `<div class="bar-chart">${visibleRows.map((row, index) => {
    const old = comparison.get(row.name);
    const oldAmount = old ? Number(old.amount || 0) : null;
    return `<div class="rank-row"><div class="rank-label"><strong>${escapeHtml(row.name)}</strong><span>${amount(row.amount)} · ${row.share}%</span></div><div class="rank-track"><span style="width:${Math.max(3, Number(row.amount || 0) / max * 100)}%;background:${colorForChart(index)}"></span>${old ? `<i style="width:${Math.max(2, oldAmount / max * 100)}%" title="Comparação: ${amount(old.amount)}"></i>` : ""}</div>${old ? `<small class="rank-comparison">antes: ${amount(old.amount)}</small>` : ""}</div>`;
  }).join("")}</div>`;
}

function monthLabel(period) {
  const value = new Date(`${period}-01T12:00:00`);
  return value.toLocaleDateString("pt-BR", { month: "short" }).replace(".", "");
}

function investmentTypeLabel(value) {
  return { FIXED_INCOME: "Renda fixa", EQUITY: "Ações", ETF: "ETFs", MUTUAL_FUND: "Fundos", SECURITY: "Previdência", COE: "COE", ACCOUNT_BALANCE: "Saldo de investimento", OTHER: "Outros" }[value] || value || "Outros";
}

function renderInvestmentList(selector, rows, emptyLabel, details) {
  const root = $(selector);
  if (!rows?.length) { root.innerHTML = `<div class="analysis-empty">${escapeHtml(emptyLabel)}</div>`; return; }
  root.innerHTML = rows.slice(0, 10).map((item) => `<article class="investment-list-item"><div><strong>${escapeHtml(item.name)}</strong><small>${escapeHtml(details(item))}</small></div><span>${amount(item.balance, item.currency || "BRL")}</span></article>`).join("");
}

function renderAnalysisTimeline(rows) {
  const root = $("#analysisTimelineChart");
  if (!rows?.length) {
    root.innerHTML = `<div class="analysis-empty">Não há evolução mensal para este recorte.</div>`;
    return;
  }
  const max = Math.max(...rows.flatMap((row) => [Number(row.expenses || 0), Number(row.income || 0)]), 0.01);
  root.innerHTML = `<div class="timeline-chart">${rows.map((row) => {
    const label = monthLabel(row.period);
    const expenses = amount(row.expenses);
    const income = amount(row.income);
    const net = amount(row.net);
    const bar = (kind, rawValue, formattedValue, valueLabel) => `<span class="timeline-bar ${kind}" tabindex="0" role="img" aria-label="${escapeHtml(`${label}: ${valueLabel} de ${formattedValue}. Saldo do mês: ${net}.`)}" style="height:${Math.max(3, Number(rawValue || 0) / max * 100)}%"><span class="timeline-tooltip"><strong>${escapeHtml(label)} · ${escapeHtml(valueLabel)}</strong><span>${escapeHtml(formattedValue)}</span><small>Saldo no mês: ${escapeHtml(net)}</small></span></span>`;
    return `<div class="timeline-column"><div class="timeline-bars">${bar("expense", row.expenses, expenses, "Gastos")}${bar("income", row.income, income, "Entradas")}</div><strong>${escapeHtml(label)}</strong><small>${escapeHtml(net)}</small></div>`;
  }).join("")}</div>`;
}

function renderAnalysis() {
  const compareControls = $("#analysisCompareControls");
  if (compareControls) compareControls.hidden = !state.analysisCompare;
  const data = state.analysis;
  const current = data?.current;
  if (!current) return;
  const comparison = data.comparison;
  const summary = current.summary;
  const comparisonSummary = comparison?.summary;
  $("#analysisPeriodContext").textContent = `${displayDate(current.period.start)} até ${displayDate(current.period.end)} · ${summary.transaction_count} transações consideradas`;
  $("#analysisExpenseTotal").textContent = amount(summary.expense_total);
  $("#analysisIncomeTotal").textContent = amount(summary.income_total);
  $("#analysisNetTotal").textContent = amount(summary.net_total);
  $("#analysisAverageExpense").textContent = amount(summary.average_daily_expense);
  $("#analysisAverageBasis").textContent = `Total gasto ÷ ${current.period.days} ${current.period.days === 1 ? "dia" : "dias"} do período`;
  renderAnalysisDelta("#analysisExpenseDelta", summary.expense_total, comparisonSummary?.expense_total, "expense");
  renderAnalysisDelta("#analysisIncomeDelta", summary.income_total, comparisonSummary?.income_total, "income");
  renderAnalysisDelta("#analysisNetDelta", summary.net_total, comparisonSummary?.net_total, "net");
  renderAnalysisDelta("#analysisAverageDelta", summary.average_daily_expense, comparisonSummary?.average_daily_expense, "expense");
  if (!state.analysisCompare || !comparisonSummary) $("#analysisAverageDelta").textContent = "Inclui dias sem gastos";

  const planning = current.planning;
  $("#analysisForecastExpenses").textContent = amount(planning.forecast_expenses);
  $("#analysisForecastIncome").textContent = planning.income_available ? amount(planning.forecast_income) : "Sem entradas";
  $("#analysisForecastBalance").textContent = planning.income_available ? amount(planning.forecast_balance) : "—";
  $("#analysisAvailableAfterFixed").textContent = planning.income_available ? amount(planning.available_after_fixed) : "—";
  $("#analysisPlanningBasis").textContent = `Base: ${current.period.days} dias`;
  $("#analysisPlanningNote").textContent = planning.income_available
    ? "A projeção usa o ritmo mensal observado no período. É uma referência para planejamento, não um limite bancário."
    : "Não há entradas no recorte. Registre ou selecione um período com receitas para estimar quanto ficará disponível depois das despesas fixas.";

  const ranking = current.rankings;
  const comparisonRanking = comparison?.rankings || {};
  $("#analysisExpenseCategoryTotal").textContent = `${summary.expense_count} gastos`;
  $("#analysisTransactionCategoryTotal").textContent = `${summary.expense_count} gastos`;
  renderRankingChart("#analysisExpenseCategoryChart", ranking.expense_category, comparisonRanking.expense_category, state.analysisChartMode);
  renderRankingChart("#analysisTransactionCategoryChart", ranking.transaction_category, comparisonRanking.transaction_category, state.analysisChartMode);
  renderRankingChart("#analysisSubcategoryChart", ranking.subcategory, comparisonRanking.subcategory, state.analysisChartMode);
  const revenue = current.revenue || {};
  const comparisonRevenue = comparison?.revenue || {};
  $("#analysisRevenueTotal").textContent = amount(revenue.total);
  $("#analysisUnclassifiedIncome").textContent = amount(revenue.unclassified_income);
  $("#analysisRevenueCount").textContent = `${revenue.count || 0} entradas classificadas`;
  renderRankingChart("#analysisRevenueChart", revenue.rankings?.subcategory, comparisonRevenue.rankings?.subcategory, state.analysisChartMode, "Nenhuma receita classificada neste período.");
  const investments = current.investments || {};
  $("#analysisInvestmentActivity").innerHTML = (investments.monthly_activity || []).map((row) => `
    <tr><th scope="row">${escapeHtml(monthLabel(row.period))}/${escapeHtml(row.period.slice(0, 4))}</th>
      <td>${amount(row.contributions)}</td><td>${amount(row.withdrawals)}</td><td>${amount(row.proceeds)}</td>
      <td>${amount(row.net_contributions)}</td><td><strong>${amount(row.cumulative_net_contributions)}</strong></td></tr>
  `).join("");
  const observedAmount = (value) => value == null ? "—" : amount(value);
  $("#analysisPortfolioReconciliation").innerHTML = (investments.portfolio_reconciliation || []).map((row) => {
    const positionNote = !row.observed_on ? "Sem posição registrada" : row.observed_on === row.cutoff
      ? displayDate(row.observed_on) : `${displayDate(row.observed_on)} · sem fechamento`;
    return `<tr><th scope="row">${escapeHtml(monthLabel(row.period))}/${escapeHtml(row.period.slice(0, 4))}</th>
      <td>${observedAmount(row.observed_balance)}<small class="investment-position-date">${escapeHtml(positionNote)}</small></td>
      <td>${observedAmount(row.portfolio_change)}</td><td>${observedAmount(row.net_contributions)}</td>
      <td>${observedAmount(row.timing_adjustment)}</td><td><strong>${observedAmount(row.unreconciled_change)}</strong></td></tr>`;
  }).join("");
  const portfolio = investments.portfolio || {};
  const accountReported = investments.account_reported_balances || {};
  $("#analysisInvestmentPortfolio").textContent = portfolio.available ? amount(portfolio.balance) : "Sem posição";
  $("#analysisInvestmentPortfolioNote").textContent = portfolio.available
    ? `${portfolio.asset_count} ativos · snapshot de ${displayDate(portfolio.snapshot_date)}${investments.portfolio_change !== null && investments.portfolio_change !== undefined ? ` · variação ${amount(investments.portfolio_change)}` : ""}`
    : "Sincronize com a Pluggy para registrar o primeiro snapshot.";
  $("#analysisInvestmentProfit").textContent = portfolio.available ? amount(portfolio.profit) : "—";
  $("#analysisInvestmentWithdrawal").textContent = portfolio.available ? amount(portfolio.withdrawal_available) : "—";
  $("#analysisInvestmentAssets").textContent = portfolio.available ? String(portfolio.asset_count) : "—";
  $("#analysisInvestmentAssetsNote").textContent = portfolio.available ? "posições ativas no último snapshot" : "Sincronize para buscar as posições.";
  $("#analysisInvestmentCount").textContent = portfolio.available ? `${portfolio.asset_count} ativos na posição` : "sem snapshot disponível";
  renderRankingChart("#analysisInvestmentChart", portfolio.allocation, [], state.analysisChartMode, "Nenhuma posição de investimento no snapshot.");
  renderInvestmentList("#analysisInvestmentMaturities", portfolio.maturities, "A Pluggy não informou vencimentos de renda fixa neste snapshot.", (item) => `${investmentTypeLabel(item.type)} · vence em ${displayDate(item.due_date)}${item.issuer ? ` · ${item.issuer}` : ""}`);
  renderInvestmentList("#analysisInvestmentPositions", portfolio.positions, "Nenhuma posição disponível no snapshot.", (item) => `${investmentTypeLabel(item.type)}${item.subtype ? ` · ${item.subtype}` : ""}${item.institution ? ` · ${item.institution}` : ""}`);
  const reportedTotals = (accountReported.balances_by_currency || []).map((entry) => amount(entry.balance, entry.currency));
  $("#analysisAccountReportedTotal").textContent = reportedTotals.join(" · ") || "—";
  renderInvestmentList(
    "#analysisAccountReportedBalances",
    accountReported.positions,
    "A Pluggy não informou cofrinhos ou saldos aplicados nas contas neste snapshot.",
    (item) => {
      const kind = { reserved_balance: "Cofrinho / saldo reservado", automatically_invested: "Aplicação automática", investment_account: "Conta de investimento" }[item.reported_kind] || "Saldo da conta";
      return `${kind}${item.account_name ? ` · ${item.account_name}` : ""}${item.institution ? ` · ${item.institution}` : ""}`;
    },
  );
  renderAnalysisTimeline(current.timeline);

  const offenders = current.offending_transactions || [];
  $("#analysisOffendersEmpty").hidden = offenders.length > 0;
  $("#analysisOffendersBody").innerHTML = offenders.map((item) => `<tr><td><strong>${escapeHtml(item.description || "Sem descrição")}</strong><small>${escapeHtml(item.source || "")}</small></td><td>${escapeHtml(item.category_path)}</td><td>${escapeHtml(displayDate(item.date))}</td><td class="amount">${amount(item.amount)}</td></tr>`).join("");
  applyAnalysisVisibility();
}

function applyAnalysisVisibility() {
  document.querySelectorAll("[data-analysis-toggle]").forEach((input) => {
    const key = input.dataset.analysisToggle;
    input.checked = state.analysisSections[key] !== false;
    const panel = document.querySelector(`[data-analysis-panel="${key}"]`);
    if (panel) panel.hidden = !input.checked || panel.dataset.analysisModePanel !== state.analysisMode;
  });
}

function setAnalysisMode(mode) {
  state.analysisMode = mode;
  document.querySelectorAll("[data-analysis-mode]").forEach((button) => button.classList.toggle("active", button.dataset.analysisMode === mode));
  applyAnalysisVisibility();
}

function loadAnalysisPreferences() {
  try {
    const saved = JSON.parse(window.localStorage.getItem("financial-interpreter-analysis") || "{}");
    if (saved.sections && typeof saved.sections === "object") state.analysisSections = { ...state.analysisSections, ...saved.sections };
    if (["bars", "donut"].includes(saved.chartMode)) state.analysisChartMode = saved.chartMode;
  } catch (_error) { /* Preferir os padrões se o armazenamento local estiver indisponível. */ }
  $("#analysisChartMode").value = state.analysisChartMode;
  applyAnalysisVisibility();
}

function syncAnalysisPeriodInputs() {
  $("#analysisStartDate").value = $("#startDate").value;
  $("#analysisEndDate").value = $("#endDate").value;
}

async function applyAnalysisPeriod() {
  const start = $("#analysisStartDate").value;
  const end = $("#analysisEndDate").value;
  if (!start || !end) {
    showMessage("Informe o início e o fim do período da análise.", true);
    return;
  }
  if (start > end) {
    showMessage("A data inicial da análise não pode ser posterior à data final.", true);
    return;
  }
  $("#startDate").value = start;
  $("#endDate").value = end;
  await loadTransactions();
}

function saveAnalysisPreferences() {
  try { window.localStorage.setItem("financial-interpreter-analysis", JSON.stringify({ sections: state.analysisSections, chartMode: state.analysisChartMode })); }
  catch (_error) { /* A personalização continua válida durante a sessão. */ }
}

async function loadAnalysis() {
  const start = $("#startDate").value;
  const end = $("#endDate").value;
  if (!start || !end) return;
  if (state.analysisCompare && (!$("#analysisCompareStart").value || !$("#analysisCompareEnd").value)) setPreviousAnalysisPeriod();
  const query = new URLSearchParams({ start, end });
  if (state.analysisCompare) {
    query.set("compare_start", $("#analysisCompareStart").value);
    query.set("compare_end", $("#analysisCompareEnd").value);
  }
  $("#analysisRefreshBtn").disabled = true;
  try {
    state.analysis = await request(`/api/analysis?${query}`);
    renderAnalysis();
  } catch (error) { showMessage(`Não foi possível carregar a análise: ${error.message}`, true); }
  finally { $("#analysisRefreshBtn").disabled = false; }
}

async function loadTransactions({ includeSuggestions = true } = {}) {
  const start = $("#startDate").value;
  const end = $("#endDate").value;
  saveReviewPeriod();
  const query = new URLSearchParams();
  if (start) query.set("start", start);
  if (end) query.set("end", end);
  if (!includeSuggestions) query.set("include_suggestions", "false");
  const data = await request(`/api/transactions?${query}`);
  state.transactions = data.items;
  state.selected = new Set([...state.selected].filter((id) => state.transactions.some((item) => item.id === id)));
  renderReviewFilters();
  renderSummary();
  renderTable();
  renderClassification();
  if (!$("#analysisView").hidden) loadAnalysis();
}

async function loadAccounts() {
  const data = await request("/api/accounts");
  state.accounts = data.items || [];
  renderReviewFilters();
  renderTable();
  renderClassification();
  renderAccounts();
}

function renderAccounts() {
  const root = $("#accountsList");
  root.innerHTML = state.accounts.length ? state.accounts.map((account) => `
    <article class="account-card">
      <div class="account-copy">
        <strong>${escapeHtml(account.alias || account.marketing_name || account.api_name || account.institution || "Conta sem nome")}</strong>
        <small>${escapeHtml(account.account_id)} · ${escapeHtml(account.source || "origem desconhecida")}</small>
      </div>
      <div class="account-names">
        <div class="account-original"><span>Nome original</span><strong>${escapeHtml(account.marketing_name || account.api_name || account.institution || account.account_id)}</strong></div>
        <label class="field-label">Nome exibido
          <input class="account-alias-input" data-account-id="${escapeHtml(account.account_id)}" value="${escapeHtml(account.alias || "")}" placeholder="Ex.: Conta principal" />
        </label>
      </div>
    </article>`).join("") : `<div class="classification-empty">As contas aparecerão aqui depois da primeira sincronização da Pluggy.</div>`;
  root.querySelectorAll(".account-alias-input").forEach((input) => input.addEventListener("change", async (event) => {
    try {
      const updated = await request(`/api/accounts/${encodeURIComponent(event.target.dataset.accountId)}/alias`, {
        method: "PUT",
        body: JSON.stringify({ alias: event.target.value || null }),
      });
      state.accounts = state.accounts.map((account) => account.account_id === updated.account_id ? { ...account, ...updated } : account);
      renderTable();
      renderClassification();
      showMessage("Nome da conta atualizado.");
    } catch (error) { showMessage(`Não foi possível salvar o nome da conta: ${error.message}`, true); }
  }));
}

async function loadSettings() {
  if (document.querySelector('meta[name="financial-api-base"]')) {
    $("#settingsStatus").textContent = "As configurações de Pluggy e Sheets no servidor ainda estão em integração. As credenciais locais não são enviadas para a nuvem.";
    document.querySelectorAll("#settingsView input, #settingsView select, #settingsView button").forEach((element) => { element.disabled = true; });
    return;
  }
  const data = await request("/api/settings");
  state.settings = data.items || [];
  state.settings.forEach((setting) => {
    const input = document.querySelector(`[data-setting="${setting.key}"]`) || document.querySelector(`[data-secret-setting="${setting.key}"]`);
    if (!input) return;
    if (input.type === "checkbox") input.checked = setting.value === "true";
    else if (setting.secret) {
      input.value = "";
      input.placeholder = setting.masked_value ? `${setting.masked_value} · ${setting.source}` : "Não configurado";
    } else input.value = setting.value || "";
  });
  const historicalWorksheet = state.settings.find((setting) => setting.key === "historical_worksheet")?.value;
  const historicalYear = state.settings.find((setting) => setting.key === "historical_year")?.value;
  if (historicalWorksheet) $("#reconciliationWorksheet").value = historicalWorksheet;
  if (historicalYear) $("#reconciliationYear").value = historicalYear;
  $("#settingsStatus").textContent = "Valores carregados. Segredos permanecem mascarados.";
}

async function saveSettings(event) {
  event.preventDefault();
  const values = {};
  const secrets = {};
  document.querySelectorAll("[data-setting]").forEach((input) => {
    values[input.dataset.setting] = input.type === "checkbox" ? String(input.checked) : input.value;
  });
  document.querySelectorAll("[data-secret-setting]").forEach((input) => {
    if (input.value.trim()) secrets[input.dataset.secretSetting] = input.value.trim();
  });
  try {
    await request("/api/settings", { method: "PUT", body: JSON.stringify({ values, secrets }) });
    await Promise.all([loadSettings(), loadHealth()]);
    showMessage("Configurações salvas. As conexões foram atualizadas para a próxima sincronização.");
  } catch (error) { showMessage(`Não foi possível salvar as configurações: ${error.message}`, true); }
}

async function createDatabaseBackup() {
  const button = $("#createBackupBtn");
  button.disabled = true;
  button.textContent = "Criando backup…";
  try {
    const result = await request("/api/backup", { method: "POST" });
    const size = new Intl.NumberFormat("pt-BR", { maximumFractionDigits: 1 }).format(result.size_bytes / (1024 * 1024));
    $("#backupStatus").textContent = `Salvo em ${result.path} · ${size} MB`;
    showMessage(`Backup criado: ${result.file_name}`);
  } catch (error) {
    showMessage(`Não foi possível criar o backup: ${error.message}`, true);
  } finally {
    button.disabled = false;
    button.textContent = "Fazer backup agora";
  }
}

async function loadClassificationTransactions() {
  renderClassification();
}

function transactionCategories() {
  return [...new Set(Object.values(state.categoryCatalog).flatMap((groups) => Object.keys(groups)))]
    .sort((left, right) => left.localeCompare(right, "pt-BR"));
}

function expensesFor(transactionCategory) {
  return Object.keys(state.categoryCatalog).filter((expense) => state.categoryCatalog[expense]?.[transactionCategory]);
}

function classifiableTransactions() {
  return sortedTransactions().filter((item) => (
    !item.excluded
    && !["consolidated", "split"].includes(item.status)
    && !["rule", "system"].includes(item.classification_origin)
  ));
}

function classificationQueues() {
  const items = classifiableTransactions();
  return {
    transaction: items.filter((item) => item.classification_origin !== "manual" || !item.transaction_category),
    expense: items.filter((item) => item.classification_origin === "manual" && item.transaction_category && expensesFor(item.transaction_category).length > 1 && !item.expense_category),
    subcategory: items.filter((item) => item.classification_origin === "manual" && item.transaction_category && item.expense_category && !item.transaction_subcategory),
  };
}

function renderClassification() {
  const queue = $("#classificationCards");
  const queues = classificationQueues();
  const allPending = queues[state.classificationStep];
  $("#transactionStageCount").textContent = queues.transaction.length;
  $("#expenseStageCount").textContent = queues.expense.length;
  $("#subcategoryStageCount").textContent = queues.subcategory.length;
  document.querySelectorAll("[data-classification-step]").forEach((tab) => tab.classList.toggle("active", tab.dataset.classificationStep === state.classificationStep));

  const expenseFilter = $("#classificationExpenseFilter");
  let pending = allPending;
  if (state.classificationStep === "subcategory") {
    const expenses = [...new Set(allPending.map((item) => item.expense_category))];
    if (!expenses.includes(state.activeSubcategoryExpense)) state.activeSubcategoryExpense = expenses[0] || null;
    pending = allPending.filter((item) => item.expense_category === state.activeSubcategoryExpense);
    expenseFilter.hidden = expenses.length === 0;
    expenseFilter.innerHTML = expenses.map((expense) => `<button type="button" class="expense-filter-button ${expense === state.activeSubcategoryExpense ? "active" : ""}" data-expense-filter="${escapeHtml(expense)}">${escapeHtml(expense)} <span>${allPending.filter((item) => item.expense_category === expense).length}</span></button>`).join("");
    expenseFilter.querySelectorAll("[data-expense-filter]").forEach((button) => button.addEventListener("click", () => {
      state.activeSubcategoryExpense = button.dataset.expenseFilter;
      state.classificationSelectedId = null;
      renderClassification();
    }));
  } else {
    expenseFilter.hidden = true;
  }

  if (!pending.some((item) => item.id === state.classificationSelectedId)) state.classificationSelectedId = null;
  $("#classificationCount").textContent = pending.length;
  const titles = { transaction: "ESCOLHA A CATEGORIA DA TRANSAÇÃO", expense: "RESOLVA AS CATEGORIAS AMBÍGUAS", subcategory: "DETALHE AS SUBCATEGORIAS" };
  $("#classificationQueueTitle").textContent = titles[state.classificationStep];
  const start = displayDate($("#startDate").value) || "início";
  const end = displayDate($("#endDate").value) || "hoje";
  $("#classificationContext").textContent = `${start} até ${end} · ${state.sortOrder === "desc" ? "mais recentes primeiro" : "mais antigas primeiro"}`;
  queue.innerHTML = pending.length ? pending.map((item) => {
    const smart = item.smart_suggestions?.[0];
    return `
    <article class="classification-card ${item.id === state.classificationSelectedId ? "selected" : ""}" draggable="true" data-classification-id="${escapeHtml(item.id)}">
      <div class="card-description">${escapeHtml(transactionDisplayName(item))}</div>
      ${smart ? `<div class="source-suggestion smart">Sugestão local: ${escapeHtml([smart.expense_category, smart.transaction_category, smart.transaction_subcategory].join(" › "))} · ${escapeHtml(confidenceLabel(smart.confidence))}</div>` : ""}
      ${item.transaction_category ? `<div class="classification-path">${escapeHtml(item.transaction_category)}${item.expense_category ? ` › ${escapeHtml(item.expense_category)}` : ""}</div>` : ""}
      <div class="card-meta"><span>${escapeHtml(displayDate(item.date))} · ${escapeHtml(accountLabel(item))}</span><span class="card-amount">${amount(item.amount)}</span></div>
    </article>`;
  }).join("") : `<div class="classification-empty">Nenhuma transação aguarda esta etapa no período selecionado.</div>`;

  queue.querySelectorAll("[data-classification-id]").forEach((card) => {
    card.addEventListener("click", () => selectClassificationCard(card.dataset.classificationId));
    card.addEventListener("dragstart", (event) => {
      selectClassificationCard(card.dataset.classificationId);
      event.dataTransfer.setData("text/plain", card.dataset.classificationId);
      event.dataTransfer.effectAllowed = "move";
      card.classList.add("dragging");
      renderClassificationDestinations(card.dataset.classificationId);
    });
    card.addEventListener("dragend", () => card.classList.remove("dragging"));
  });
  updateSelectedTransactionHint();
  renderClassificationDestinations(state.classificationSelectedId);
}

function selectClassificationCard(transactionId) {
  state.classificationSelectedId = transactionId;
  $("#classificationCards").querySelectorAll("[data-classification-id]").forEach((card) => card.classList.toggle("selected", card.dataset.classificationId === transactionId));
  updateSelectedTransactionHint();
  renderClassificationDestinations(transactionId);
}

function updateSelectedTransactionHint() {
  const selected = state.transactions.find((item) => item.id === state.classificationSelectedId);
  $("#selectedTransactionHint").textContent = selected ? `Selecionada: ${selected.description}` : "Arraste uma transação";
}

function destinationButton(value, label, enabled = true, detail = "") {
  return `<button class="classification-destination ${enabled ? "compatible" : "incompatible"}" type="button" data-classification-value="${escapeHtml(value)}" ${enabled ? "" : "disabled"}><strong>${escapeHtml(label)}</strong>${detail ? `<span>${escapeHtml(detail)}</span>` : ""}</button>`;
}

function attachClassificationDestinations() {
  $("#classificationDestinations").querySelectorAll("[data-classification-value]:not(:disabled)").forEach((zone) => {
    zone.addEventListener("dragover", (event) => { event.preventDefault(); zone.classList.add("dragover"); });
    zone.addEventListener("dragleave", () => zone.classList.remove("dragover"));
    zone.addEventListener("drop", async (event) => {
      event.preventDefault();
      zone.classList.remove("dragover");
      await applyClassificationStage(event.dataTransfer.getData("text/plain"), zone.dataset.classificationValue);
    });
    zone.addEventListener("click", async () => {
      if (!state.classificationSelectedId) {
        showMessage("Selecione uma transação antes de escolher o destino.", true);
        return;
      }
      await applyClassificationStage(state.classificationSelectedId, zone.dataset.classificationValue);
    });
  });
}

function renderClassificationDestinations(transactionId = null) {
  const root = $("#classificationDestinations");
  const tree = $("#classificationTree");
  const selected = state.transactions.find((item) => item.id === transactionId);
  if (state.classificationView === "tree") {
    root.hidden = true;
    tree.hidden = false;
    renderClassificationTree(selected);
    return;
  }
  root.hidden = false;
  tree.hidden = true;
  if (state.classificationStep === "transaction") {
    $("#classificationDestinationTitle").textContent = "Categorias de transação";
    $("#classificationDestinationHint").textContent = "Distribua os lançamentos por assunto. A classificação da fonte aparece apenas como sugestão.";
    root.innerHTML = transactionCategories().map((category) => destinationButton(category, category)).join("");
  } else if (state.classificationStep === "expense") {
    $("#classificationDestinationTitle").textContent = "Grupos financeiros";
    $("#classificationDestinationHint").textContent = selected ? "Somente os grupos financeiros compatíveis permanecem disponíveis para esta transação." : "Comece a arrastar uma transação para revelar os destinos compatíveis.";
    const compatible = selected ? expensesFor(selected.transaction_category) : Object.keys(state.categoryCatalog);
    root.innerHTML = Object.keys(state.categoryCatalog).map((expense) => destinationButton(expense, expense, !selected || compatible.includes(expense))).join("");
  } else {
    $("#classificationDestinationTitle").textContent = state.activeSubcategoryExpense ? `Subcategorias de ${state.activeSubcategoryExpense}` : "Subcategorias";
    $("#classificationDestinationHint").textContent = selected ? `Mostrando apenas opções de ${selected.transaction_category}.` : "Selecione uma transação para reduzir as opções ao grupo correspondente.";
    const groups = state.categoryCatalog[state.activeSubcategoryExpense] || {};
    const visibleGroups = selected ? [[selected.transaction_category, groups[selected.transaction_category] || []]] : Object.entries(groups);
    root.innerHTML = visibleGroups.map(([group, subcategories]) => `<div class="destination-group"><h4>${escapeHtml(group)}</h4>${subcategories.map((subcategory) => destinationButton(subcategory, subcategory, true)).join("")}</div>`).join("") || `<p class="step-placeholder">Nenhuma subcategoria disponível neste grupo.</p>`;
  }
  attachClassificationDestinations();
}

function treeLeafCompatible(item, expense, transaction, subcategory) {
  if (!item) return true;
  if (item.transaction_category && item.transaction_category !== transaction) return false;
  if (item.expense_category && item.expense_category !== expense) return false;
  if (item.transaction_subcategory && item.transaction_subcategory !== subcategory) return false;
  return true;
}

function renderClassificationTree(selected) {
  const root = $("#classificationTree");
  const paths = Object.entries(state.categoryCatalog).flatMap(([expense, groups]) => (
    Object.entries(groups).flatMap(([transaction, subcategories]) => (
      subcategories.map((subcategory) => ({ expense, transaction, subcategory }))
    ))
  ));
  const tree = paths.length ? `
    <div class="tree-flow">
      <div class="tree-level">
        <span class="tree-level-title">Subcategoria · destino</span>
        ${paths.map(({ expense, transaction, subcategory }) => {
          const enabled = treeLeafCompatible(selected, expense, transaction, subcategory);
          return `<button class="tree-leaf ${enabled ? "compatible" : "incompatible"}" type="button" data-tree-expense="${escapeHtml(expense)}" data-tree-transaction="${escapeHtml(transaction)}" data-tree-subcategory="${escapeHtml(subcategory)}" ${enabled ? "" : "disabled"}>${escapeHtml(subcategory)}<small>${escapeHtml(expense)} › ${escapeHtml(transaction)}</small></button>`;
        }).join("")}
      </div>
      <div class="tree-level">
        <span class="tree-level-title">Categoria de transação</span>
        ${paths.filter((path, index, all) => all.findIndex((candidate) => candidate.expense === path.expense && candidate.transaction === path.transaction) === index).map((path) => `<div class="tree-node tree-transaction-node"><small>${escapeHtml(path.expense)}</small><strong>${escapeHtml(path.transaction)}</strong></div>`).join("")}
      </div>
      <div class="tree-level">
        <span class="tree-level-title">Grupo financeiro</span>
        ${Object.keys(state.categoryCatalog).map((expense) => `<div class="tree-node tree-expense-node">${escapeHtml(expense)}</div>`).join("")}
      </div>
    </div>` : `<div class="tree-placeholder">Selecione ou arraste uma transação para liberar os destinos compatíveis.</div>`;
  root.innerHTML = tree;
  root.querySelectorAll("[data-tree-subcategory]:not(:disabled)").forEach((leaf) => {
    leaf.addEventListener("dragover", (event) => { event.preventDefault(); leaf.classList.add("dragover"); });
    leaf.addEventListener("dragleave", () => leaf.classList.remove("dragover"));
    leaf.addEventListener("drop", async (event) => {
      event.preventDefault();
      leaf.classList.remove("dragover");
      await applyTreeClassification(event.dataTransfer.getData("text/plain"), leaf);
    });
    leaf.addEventListener("click", async () => {
      if (!state.classificationSelectedId) {
        showMessage("Selecione uma transação antes de escolher o destino.", true);
        return;
      }
      await applyTreeClassification(state.classificationSelectedId, leaf);
    });
  });
}

async function applyTreeClassification(transactionId, leaf) {
  try {
    await request(`/api/transactions/${transactionId}/classification`, {
      method: "POST",
      body: JSON.stringify({
        expense_category: leaf.dataset.treeExpense,
        transaction_category: leaf.dataset.treeTransaction,
        transaction_subcategory: leaf.dataset.treeSubcategory,
      }),
    });
    state.classificationSelectedId = null;
    await loadTransactions({ includeSuggestions: false });
    showMessage(`Classificação salva em ${leaf.dataset.treeSubcategory}.`);
  } catch (error) { showMessage(`Não foi possível classificar: ${error.message}`, true); }
}

async function loadCategories() {
  const data = await request("/api/categories");
  state.categoryCatalog = data.categories || {};
  renderReviewFilters();
  initializeManualCategorySelector();
  initializeRuleSelectors();
  renderClassification();
}

function manualCategories() {
  const options = [];
  Object.entries(state.categoryCatalog).forEach(([expense, groups]) => Object.entries(groups).forEach(([transaction, subcategories]) => subcategories.forEach((subcategory) => {
    options.push({ value: JSON.stringify([expense, transaction, subcategory]), legacyValue: subcategory, label: `${expense} › ${transaction} › ${subcategory}` });
  })));
  return options;
}

function initializeManualCategorySelector(selectedValue = null) {
  const select = $("#manualCategory");
  const options = manualCategories();
  select.innerHTML = `<option value="">Sem categoria</option>${options.map((option) => `<option value="${escapeHtml(option.value)}">${escapeHtml(option.label)}</option>`).join("")}`;
  if (selectedValue) {
    const matchingValue = options.some((option) => option.value === selectedValue)
      ? selectedValue
      : options.find((option) => option.legacyValue === selectedValue)?.value;
    if (matchingValue) select.value = matchingValue;
  }
}

function renderManualTemplates(selectedId = $("#manualTemplate").value) {
  const select = $("#manualTemplate");
  select.innerHTML = `<option value="">Sem template</option>${state.manualTemplates.map((template) => `<option value="${escapeHtml(template.id)}">${escapeHtml(template.name)}</option>`).join("")}`;
  select.value = state.manualTemplates.some((template) => template.id === selectedId) ? selectedId : "";
  $("#deleteManualTemplateBtn").disabled = !select.value;
}

async function loadManualTemplates() {
  const data = await request("/api/manual-templates");
  state.manualTemplates = data.items || [];
  renderManualTemplates();
}

function applyManualTemplate(templateId) {
  const template = state.manualTemplates.find((item) => item.id === templateId);
  if (!template) {
    $("#deleteManualTemplateBtn").disabled = true;
    $("#manualTemplateName").value = "";
    showTemplateFeedback("");
    return;
  }
  $("#manualDate").value = template.date;
  $("#manualDirection").value = template.direction;
  $("#manualAccount").value = template.account_id;
  $("#manualDescription").value = template.description;
  initializeManualCategorySelector(template.category || null);
  $("#manualAmount").value = "";
  $("#manualTemplateName").value = template.name;
  $("#deleteManualTemplateBtn").disabled = false;
  showTemplateFeedback(`Template “${template.name}” carregado.`);
}

function resetManualAmount() {
  $("#manualAmount").value = "";
  $("#manualAmount").focus();
}

function showTemplateFeedback(message, error = false) {
  const node = $("#manualTemplateFeedback");
  node.textContent = message;
  node.classList.toggle("error", error);
}

async function saveManualTemplate() {
  const fields = Object.fromEntries(new FormData($("#manualForm")).entries());
  const name = $("#manualTemplateName").value.trim();
  const button = $("#saveManualTemplateBtn");
  showTemplateFeedback("");
  if (!name) {
    showTemplateFeedback("Dê um nome ao template antes de salvar.", true);
    $("#manualTemplateName").focus();
    return;
  }
  if (!fields.date || !fields.account_id?.trim() || !fields.description?.trim()) {
    showTemplateFeedback("Preencha data, conta ou cartão e descrição antes de salvar o template.", true);
    return;
  }
  button.disabled = true;
  button.textContent = "Salvando…";
  try {
    const template = await request("/api/manual-templates", {
      method: "POST",
      body: JSON.stringify({
        name,
        date: fields.date,
        direction: fields.direction,
        account_id: fields.account_id,
        description: fields.description,
        category: fields.category || null,
      }),
    });
    state.manualTemplates.push(template);
    renderManualTemplates(template.id);
    showTemplateFeedback(`Template “${template.name}” salvo. O valor não faz parte dele.`);
    showMessage(`Template “${template.name}” salvo. O valor não faz parte dele.`);
  } catch (error) {
    showTemplateFeedback(`Não foi possível salvar: ${error.message}`, true);
    showMessage(`Não foi possível salvar o template: ${error.message}`, true);
  } finally {
    button.disabled = false;
    button.textContent = "Salvar campos como template";
  }
}

async function deleteManualTemplate() {
  const templateId = $("#manualTemplate").value;
  const template = state.manualTemplates.find((item) => item.id === templateId);
  if (!template || !window.confirm(`Excluir o template “${template.name}”?`)) return;
  try {
    await request(`/api/manual-templates/${template.id}`, { method: "DELETE" });
    state.manualTemplates = state.manualTemplates.filter((item) => item.id !== template.id);
    renderManualTemplates("");
    showMessage("Template excluído.");
  } catch (error) { showMessage(`Não foi possível excluir o template: ${error.message}`, true); }
}

async function applyClassificationStage(transactionId, value) {
  if (!transactionId) return;
  const paths = { transaction: "transaction-category", expense: "expense-category", subcategory: "subcategory" };
  try {
    await request(`/api/transactions/${transactionId}/classification/${paths[state.classificationStep]}`, {
      method: "POST",
      body: JSON.stringify({ value }),
    });
    state.classificationSelectedId = null;
    await loadTransactions({ includeSuggestions: false });
    showMessage(`Etapa salva em ${value}.`);
  } catch (error) { showMessage(`Não foi possível classificar: ${error.message}`, true); }
}

function setSelectOptions(select, values, selectedValue = null) {
  select.innerHTML = values.map((value) => `<option value="${escapeHtml(value)}" ${value === selectedValue ? "selected" : ""}>${escapeHtml(value)}</option>`).join("");
}

const ruleOperatorLabels = { contains: "contém", equals: "é exatamente", starts_with: "começa com", ends_with: "termina com" };

function ruleConditions(rule) {
  return rule.conditions?.length ? rule.conditions : [{ match_type: rule.match_type, pattern: rule.pattern }];
}

function conditionMarkup(condition, removable) {
  return `<div class="rule-condition-grid rule-condition-row"><label class="field-label">Quando o nome<select data-rule-match-type><option value="contains" ${condition.match_type === "contains" ? "selected" : ""}>contém</option><option value="equals" ${condition.match_type === "equals" ? "selected" : ""}>é exatamente</option><option value="starts_with" ${condition.match_type === "starts_with" ? "selected" : ""}>começa com</option><option value="ends_with" ${condition.match_type === "ends_with" ? "selected" : ""}>termina com</option></select></label><label class="field-label">Texto procurado<input data-rule-pattern type="text" value="${escapeHtml(condition.pattern || "")}" placeholder="Ex.: Zaffari" required /></label>${removable ? '<button class="icon-button remove-rule-condition" type="button" title="Remover condição" aria-label="Remover condição">×</button>' : ""}</div>`;
}

function renderRuleConditions(containerId, conditions = [{ match_type: "contains", pattern: "" }]) {
  const container = $(`#${containerId}`);
  container.innerHTML = conditions.map((condition, index) => conditionMarkup(condition, conditions.length > 1 || index > 0)).join("");
  container.querySelectorAll(".remove-rule-condition").forEach((button) => button.addEventListener("click", () => {
    button.closest(".rule-condition-row").remove();
    const rows = container.querySelectorAll(".rule-condition-row");
    if (!rows.length) renderRuleConditions(containerId);
    else if (rows.length === 1) rows[0].querySelector(".remove-rule-condition")?.remove();
  }));
}

function addRuleCondition(containerId) {
  const conditions = collectRuleConditions(containerId);
  conditions.push({ match_type: "contains", pattern: "" });
  renderRuleConditions(containerId, conditions);
}

function collectRuleConditions(containerId) {
  return [...$(`#${containerId}`).querySelectorAll(".rule-condition-row")].map((row) => ({
    match_type: row.querySelector("[data-rule-match-type]").value,
    pattern: row.querySelector("[data-rule-pattern]").value.trim(),
  })).filter((condition) => condition.pattern);
}

function updateRuleExpenseOptions(prefix = "rule", selectedExpense = null, selectedSubcategory = null) {
  const transactionCategory = $(`#${prefix}TransactionCategory`).value;
  const expenses = expensesFor(transactionCategory);
  setSelectOptions($(`#${prefix}ExpenseCategory`), expenses, selectedExpense);
  updateRuleSubcategoryOptions(prefix, selectedSubcategory);
}

function updateRuleSubcategoryOptions(prefix = "rule", selectedSubcategory = null) {
  const transactionCategory = $(`#${prefix}TransactionCategory`).value;
  const expenseCategory = $(`#${prefix}ExpenseCategory`).value;
  setSelectOptions($(`#${prefix}TransactionSubcategory`), state.categoryCatalog[expenseCategory]?.[transactionCategory] || [], selectedSubcategory);
}

function initializeRuleSelectors(prefix = "rule", values = {}) {
  setSelectOptions($(`#${prefix}TransactionCategory`), transactionCategories(), values.transaction_category);
  updateRuleExpenseOptions(prefix, values.expense_category, values.transaction_subcategory);
}

function rulePayload(prefix, conditionsContainerId) {
  return {
    name: $(`#${prefix}Name`).value.trim(),
    conditions: collectRuleConditions(conditionsContainerId),
    transaction_category: $(`#${prefix}TransactionCategory`).value,
    expense_category: $(`#${prefix}ExpenseCategory`).value,
    transaction_subcategory: $(`#${prefix}TransactionSubcategory`).value,
  };
}

function resetRuleEditor() {
  state.editingRuleId = null;
  $("#ruleForm").reset();
  $("#ruleFormTitle").textContent = "Nova regra";
  $("#ruleFormHint").textContent = "Basta uma condição corresponder.";
  $("#ruleSubmitBtn").textContent = "Criar e aplicar regra";
  $("#cancelRuleEditBtn").hidden = true;
  renderRuleConditions("ruleConditions");
  initializeRuleSelectors();
}

function editRule(ruleId) {
  const rule = state.rules.find((item) => item.id === ruleId);
  if (!rule) return;
  state.editingRuleId = ruleId;
  $("#ruleName").value = rule.name;
  $("#ruleFormTitle").textContent = "Editar regra";
  $("#ruleFormHint").textContent = "Basta uma condição corresponder.";
  $("#ruleSubmitBtn").textContent = "Salvar alterações";
  $("#cancelRuleEditBtn").hidden = false;
  renderRuleConditions("ruleConditions", ruleConditions(rule));
  initializeRuleSelectors("rule", rule);
  $("#ruleForm").scrollIntoView({ behavior: "smooth", block: "start" });
}

async function submitRuleForm(event, prefix, conditionsContainerId, ruleId = null) {
  event.preventDefault();
  const payload = rulePayload(prefix, conditionsContainerId);
  if (!payload.conditions.length) {
    showMessage("Adicione pelo menos uma condição com texto.", true);
    return;
  }
  const button = event.currentTarget.querySelector('[type="submit"]');
  button.disabled = true;
  try {
    const result = await request(
      ruleId ? `/api/classification-rules/${ruleId}` : "/api/classification-rules",
      { method: ruleId ? "PUT" : "POST", body: JSON.stringify(payload) },
    );
    await Promise.all([loadRules(), loadTransactions()]);
    if (prefix === "rule") resetRuleEditor();
    else {
      $(".detail-rule-builder").open = false;
      prepareDetailRuleBuilder(state.transactionDetail.transaction);
    }
    showMessage(ruleId ? `Regra atualizada e aplicada a ${result.affected || 0} transações.` : `Regra criada e aplicada a ${result.affected || 0} transações.`);
  } catch (error) {
    showMessage(`Não foi possível salvar a regra: ${error.message}`, true);
  } finally {
    button.disabled = false;
  }
}

async function loadRules() {
  const data = await request("/api/classification-rules");
  state.rules = data.items || [];
  renderRules();
}

function renderRules() {
  const query = normalizedSearch(state.rulesSearch);
  const rules = state.rules.filter((rule) => !query || normalizedSearch([rule.name, ...ruleConditions(rule).map((condition) => `${condition.match_type} ${condition.pattern}`)].join(" ")).includes(query));
  $("#rulesCount").textContent = `${rules.length}${rules.length !== state.rules.length ? ` de ${state.rules.length}` : ""} ${state.rules.length === 1 ? "regra" : "regras"}`;
  $("#rulesList").innerHTML = rules.length ? rules.map((rule) => `
    <article class="rule-card">
      <div class="rule-card-copy"><strong>${escapeHtml(rule.name)}</strong>${ruleConditions(rule).map((condition) => `<span>Nome ${ruleOperatorLabels[condition.match_type] || escapeHtml(condition.match_type)} “${escapeHtml(condition.pattern)}”</span>`).join("")}<small>${escapeHtml(rule.transaction_category)} › ${escapeHtml(rule.expense_category)} › ${escapeHtml(rule.transaction_subcategory)}</small></div>
      <div class="rule-card-actions"><button class="row-action" type="button" data-edit-rule="${escapeHtml(rule.id)}">Editar</button><button class="row-action danger" type="button" data-delete-rule="${escapeHtml(rule.id)}">Excluir</button></div>
    </article>`).join("") : `<div class="classification-empty">Nenhuma regra criada. As transações seguem para as filas manuais.</div>`;
  $("#rulesList").querySelectorAll("[data-edit-rule]").forEach((button) => button.addEventListener("click", () => editRule(button.dataset.editRule)));
  $("#rulesList").querySelectorAll("[data-delete-rule]").forEach((button) => button.addEventListener("click", async () => {
    try {
      const result = await request(`/api/classification-rules/${button.dataset.deleteRule}`, { method: "DELETE" });
      await Promise.all([loadRules(), loadTransactions()]);
      showMessage(`Regra excluída. ${result.affected || 0} transações foram reavaliadas.`);
    } catch (error) { showMessage(error.message, true); }
  }));
}

function setRulesMode(mode) {
  state.rulesMode = mode;
  $("#classificationRulesPane").hidden = mode !== "classification";
  $("#exclusionRulesPane").hidden = mode !== "exclusion";
  document.querySelectorAll("[data-rules-mode]").forEach((button) => button.classList.toggle("active", button.dataset.rulesMode === mode));
}

function resetExclusionRuleEditor() {
  state.editingExclusionRuleId = null;
  $("#exclusionRuleForm").reset();
  $("#exclusionRuleFormTitle").textContent = "Nova regra de desclassificação";
  $("#exclusionRuleSubmitBtn").textContent = "Criar e aplicar regra";
  $("#cancelExclusionRuleEditBtn").hidden = true;
  renderRuleConditions("exclusionRuleConditions");
}

function editExclusionRule(ruleId) {
  const rule = state.exclusionRules.find((item) => item.id === ruleId);
  if (!rule) return;
  state.editingExclusionRuleId = ruleId;
  $("#exclusionRuleName").value = rule.name;
  $("#exclusionRuleFormTitle").textContent = "Editar regra de desclassificação";
  $("#exclusionRuleSubmitBtn").textContent = "Salvar alterações";
  $("#cancelExclusionRuleEditBtn").hidden = false;
  renderRuleConditions("exclusionRuleConditions", ruleConditions(rule));
  $("#exclusionRuleForm").scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderExclusionRules() {
  const query = normalizedSearch(state.rulesSearch);
  const visible = state.exclusionRules.filter((rule) => !query || normalizedSearch([rule.name, ...ruleConditions(rule).map((condition) => `${condition.match_type} ${condition.pattern}`)].join(" ")).includes(query));
  $("#exclusionRulesCount").textContent = `${visible.length}${visible.length !== state.exclusionRules.length ? ` de ${state.exclusionRules.length}` : ""} ${state.exclusionRules.length === 1 ? "regra" : "regras"}`;
  $("#systemExclusionRulesList").innerHTML = state.systemExclusionRules.map((rule) => `<article class="rule-card"><div class="rule-card-copy"><strong>${escapeHtml(rule.name)}</strong><small>${escapeHtml(rule.description)}</small></div><span class="badge exported">sistema</span></article>`).join("") || `<div class="classification-empty">Nenhuma proteção interna informada.</div>`;
  $("#exclusionRulesList").innerHTML = visible.length ? visible.map((rule) => `<article class="rule-card"><div class="rule-card-copy"><strong>${escapeHtml(rule.name)}</strong>${ruleConditions(rule).map((condition) => `<span>Nome ${ruleOperatorLabels[condition.match_type] || escapeHtml(condition.match_type)} “${escapeHtml(condition.pattern)}”</span>`).join("")}<small>Será desconsiderada automaticamente.</small></div><div class="rule-card-actions"><button class="row-action" type="button" data-edit-exclusion-rule="${escapeHtml(rule.id)}">Editar</button><button class="row-action danger" type="button" data-delete-exclusion-rule="${escapeHtml(rule.id)}">Excluir</button></div></article>`).join("") : `<div class="classification-empty">Nenhuma regra criada. Use-a para aplicações, PIX Saque Troco e outras movimentações que não devem virar despesa.</div>`;
  $("#exclusionRulesList").querySelectorAll("[data-edit-exclusion-rule]").forEach((button) => button.addEventListener("click", () => editExclusionRule(button.dataset.editExclusionRule)));
  $("#exclusionRulesList").querySelectorAll("[data-delete-exclusion-rule]").forEach((button) => button.addEventListener("click", async () => {
    try {
      const result = await request(`/api/exclusion-rules/${button.dataset.deleteExclusionRule}`, { method: "DELETE" });
      await Promise.all([loadExclusionRules(), loadTransactions({ includeSuggestions: false })]);
      showMessage(`Regra excluída. ${result.affected || 0} transações foram reavaliadas.`);
    } catch (error) { showMessage(error.message, true); }
  }));
}

async function loadExclusionRules() {
  const data = await request("/api/exclusion-rules");
  state.exclusionRules = data.items || [];
  state.systemExclusionRules = data.system_items || [];
  renderExclusionRules();
}

async function submitExclusionRuleForm(event) {
  event.preventDefault();
  const conditions = collectRuleConditions("exclusionRuleConditions");
  if (!conditions.length) { showMessage("Adicione pelo menos uma condição com texto.", true); return; }
  const payload = { name: $("#exclusionRuleName").value.trim(), conditions };
  const ruleId = state.editingExclusionRuleId;
  const button = $("#exclusionRuleSubmitBtn");
  button.disabled = true;
  try {
    const result = await request(ruleId ? `/api/exclusion-rules/${ruleId}` : "/api/exclusion-rules", { method: ruleId ? "PUT" : "POST", body: JSON.stringify(payload) });
    await Promise.all([loadExclusionRules(), loadTransactions({ includeSuggestions: false })]);
    resetExclusionRuleEditor();
    showMessage(ruleId ? `Regra atualizada e aplicada a ${result.affected || 0} transações.` : `Regra criada e aplicada a ${result.affected || 0} transações.`);
  } catch (error) { showMessage(`Não foi possível salvar a regra: ${error.message}`, true); }
  finally { button.disabled = false; }
}

async function loadHealth() {
  try {
    const data = await request("/api/health");
    const status = $("#syncStatus");
    state.pluggyConfigured = Boolean(data.pluggy_configured);
    status.textContent = data.pluggy_mode === "api"
      ? "Pluggy API conectada"
      : (data.pluggy_configured ? "Meu Pluggy conectado" : "Pluggy pendente");
    status.className = `status-pill ${data.pluggy_configured ? "success" : "neutral"}`;
    state.sheetsConfigured = Boolean(data.sheets_configured);
    const sheetsStatus = $("#sheetsStatus");
    sheetsStatus.textContent = state.sheetsConfigured ? "Google Sheets conectado" : "Google Sheets pendente";
    sheetsStatus.className = `status-pill ${state.sheetsConfigured ? "success" : "neutral"}`;
  } catch (error) {
    $("#syncStatus").textContent = "Aplicação offline";
    $("#syncStatus").className = "status-pill error";
    $("#sheetsStatus").textContent = "Google Sheets indisponível";
    $("#sheetsStatus").className = "status-pill error";
  }
}

async function sync() {
  $("#syncBtn").disabled = true;
  showMessage("Sincronizando dados...");
  try { const result = await request("/api/sync", { method: "POST" }); showMessage(result.message || `${result.count || 0} registros sincronizados.`); await Promise.all([loadTransactions(), loadHealth()]); }
  catch (error) { showMessage(error.message, true); }
  finally { $("#syncBtn").disabled = false; }
}

async function importBradesco() {
  setView("import");
}

function renderSelectedFiles() {
  const node = $("#selectedFiles");
  $("#processPdfsBtn").disabled = state.selectedFiles.length === 0;
  node.innerHTML = state.selectedFiles.map((file, index) => `
    <div class="file-chip"><strong>${escapeHtml(file.name)}</strong><span class="muted">${Math.max(1, Math.round(file.size / 1024))} KB <button type="button" data-remove-file="${index}" aria-label="Remover ${escapeHtml(file.name)}">×</button></span></div>`).join("");
  node.querySelectorAll("[data-remove-file]").forEach((button) => button.addEventListener("click", () => {
    state.selectedFiles.splice(Number(button.dataset.removeFile), 1);
    renderSelectedFiles();
  }));
}

async function processPdfs() {
  if (!state.selectedFiles.length) return;
  $("#processPdfsBtn").disabled = true;
  showMessage("Processando arquivos...");
  try {
    const pdfs = state.selectedFiles.filter((file) => file.name.toLowerCase().endsWith(".pdf"));
    const csvs = state.selectedFiles.filter((file) => file.name.toLowerCase().endsWith(".csv"));
    let result = { count: 0, issues: [], corrected_dates: 0, updated: 0, backup_path: null };
    if (pdfs.length) {
      const pdfData = new FormData();
      pdfs.forEach((file) => pdfData.append("files", file, file.name));
      const password = $("#pdfPassword").value;
      if (password) pdfData.append("password", password);
      const pdfResult = await request("/api/import/bradesco/files", { method: "POST", body: pdfData });
      result.count += pdfResult.count || 0;
      result.corrected_dates = pdfResult.corrected_dates || 0;
      result.updated = pdfResult.updated || 0;
      result.backup_path = pdfResult.backup_path;
    }
    if (csvs.length) {
      const csvData = new FormData();
      csvs.forEach((file) => csvData.append("files", file, file.name));
      const csvResult = await request("/api/import/csv/files", { method: "POST", body: csvData });
      result.count += csvResult.count || 0;
      result.issues = csvResult.issues || [];
    }
    state.selectedFiles = [];
    renderSelectedFiles();
    $("#pdfPassword").value = "";
    await loadTransactions();
    showMessage(`${result.count || 0} lançamentos processados sem duplicar arquivos anteriores.${bradescoReimportMessage(result)}${result.issues.length ? ` ${result.issues.length} linhas ficaram pendentes.` : ""}`);
  } catch (error) { showMessage(error.message, true); }
  finally { $("#processPdfsBtn").disabled = state.selectedFiles.length === 0; }
}

async function processLocalPdfs() {
  $("#importLocalBtn").disabled = true;
  showMessage("Lendo PDFs de docs-local...");
  try {
    const data = new FormData();
    const password = $("#pdfPassword").value;
    if (password) data.append("password", password);
    const result = await request("/api/import/bradesco", { method: "POST", body: data });
    await loadTransactions();
    $("#pdfPassword").value = "";
    showMessage(result.message || `${result.count || 0} lançamentos processados.${bradescoReimportMessage(result)}`);
  } catch (error) { showMessage(error.message, true); }
  finally { $("#importLocalBtn").disabled = false; }
}

function bradescoReimportMessage(result) {
  if (!result.updated) return "";
  return ` ${result.updated} lançamentos existentes atualizados; ${result.corrected_dates || 0} datas de parcelas corrigidas.${result.backup_path ? " Backup local salvo antes da correção." : ""}`;
}

function reconciliationStatus(status) {
  return {
    matched: { label: "Encontrado", className: "success" },
    partial: { label: "Parcial", className: "warning" },
    ambiguous: { label: "Ambíguo", className: "warning" },
    unmatched: { label: "Não encontrado", className: "neutral" },
  }[status] || { label: status, className: "neutral" };
}

function reconciliationConfidence(confidence) {
  return { high: "Confiança alta", medium: "Confiança média", low: "Confiança baixa" }[confidence] || "";
}

function displayPeriod(value) {
  const match = String(value || "").match(/^(\d{4})-(\d{2})$/);
  if (!match) return value || "";
  const month = new Date(`${value}-01T12:00:00`).toLocaleDateString("pt-BR", { month: "short" }).replace(".", "");
  return `${month}/${match[1]}`;
}

function reconciliationTransaction(item, alternative = false) {
  return `<div class="reconciliation-transaction ${alternative ? "alternative" : ""}">
    <div><strong>${escapeHtml(transactionDisplayName(item))}</strong><small>${escapeHtml(displayDate(item.date))} · ${escapeHtml(accountLabel(item))}</small></div>
    <span>${amount(item.amount)}</span>
  </div>`;
}

function reconciliationApplyButton(item, transactions, alternativeIndex = null) {
  if (!transactions.length) return "";
  const alreadyClassified = transactions.every((transaction) => (
    transaction.expense_category === item.expense_category
    && transaction.transaction_category === item.transaction_category
    && transaction.transaction_subcategory === item.transaction_subcategory
    && transaction.classification_origin === "manual"
  ));
  if (alreadyClassified) return "";
  const alternative = alternativeIndex === null ? "selected" : String(alternativeIndex);
  const label = transactions.length === 1 ? "Aplicar categoria à transação" : `Aplicar categoria a ${transactions.length} transações`;
  return `<button class="button secondary reconciliation-apply" type="button" data-reconciliation-item="${escapeHtml(item.id)}" data-reconciliation-alternative="${alternative}">${label}</button>`;
}

function renderReconciliation() {
  const result = state.reconciliation;
  const results = $("#reconciliationResults");
  if (!result) {
    results.hidden = true;
    return;
  }
  results.hidden = false;
  const summary = result.summary || {};
  $("#reconciliationCells").textContent = summary.cells || 0;
  $("#reconciliationMatched").textContent = summary.matched || 0;
  $("#reconciliationReview").textContent = (summary.partial || 0) + (summary.ambiguous || 0) + (summary.unmatched || 0) + (summary.parse_issues || 0);
  $("#reconciliationTransactions").textContent = summary.matched_transactions || 0;
  $("#reconciliationResultTitle").textContent = `${summary.matched || 0} de ${summary.cells || 0} células explicadas`;
  $("#reconciliationResultMeta").textContent = `${result.filename} · ${result.worksheet} · fonte ${result.source === "pluggy_api" ? "Pluggy API" : result.source === "meu_pluggy" ? "Meu Pluggy (fallback)" : "não disponível"} · ${amount(summary.matched_total || 0)} encontrados de ${amount(summary.sheet_total || 0)}${summary.parse_issues ? ` · ${summary.parse_issues} fórmulas não puderam ser interpretadas` : ""}`;
  const filter = $("#reconciliationStatusFilter").value;
  const items = (result.items || []).filter((item) => filter === "all" || item.status === filter);
  $("#reconciliationItems").innerHTML = items.length ? items.map((item) => {
    const status = reconciliationStatus(item.status);
    const matches = (item.transactions || []).map((transaction) => reconciliationTransaction(transaction)).join("");
    const alternatives = (item.alternatives || []).map((alternative, index) => `<div class="reconciliation-alternative"><strong>Possibilidade ${index + 1}</strong>${alternative.map((transaction) => reconciliationTransaction(transaction, true)).join("")}${reconciliationApplyButton(item, alternative, index)}</div>`).join("");
    let detail = `<p class="reconciliation-empty-detail">Nenhuma combinação das transações do mês fecha este valor.</p>`;
    if (item.status === "ambiguous") detail = alternatives;
    else if (matches) detail = `${matches}${reconciliationApplyButton(item, item.transactions || [])}`;
    return `<article class="reconciliation-item">
      <div class="reconciliation-item-heading">
        <div><span>${escapeHtml(displayPeriod(item.period))} · célula ${escapeHtml(item.source_cell)}</span><strong>${escapeHtml(item.category_path)}</strong></div>
        <div class="reconciliation-item-value"><strong>${amount(item.sheet_amount)}</strong><span class="match-badge ${status.className}">${status.label}</span></div>
      </div>
      <div class="reconciliation-item-meta">
        <span>${item.match_method === "components" ? "Comparação pelos valores da fórmula" : "Combinação pelo total da célula"}</span>
        ${item.confidence ? `<span>${reconciliationConfidence(item.confidence)}</span>` : ""}
        ${item.already_classified ? `<span class="mapped-badge">Já categorizada corretamente</span>` : ""}
        ${item.formula ? `<code>${escapeHtml(item.formula)}</code>` : ""}
      </div>
      <div class="reconciliation-matches">${detail}</div>
    </article>`;
  }).join("") : `<div class="classification-empty">Nenhum resultado para este filtro.</div>`;
  $("#reconciliationItems").querySelectorAll("[data-reconciliation-item]").forEach((button) => button.addEventListener("click", () => applyReconciliationClassification(button)));
}

async function applyReconciliationClassification(button) {
  const item = (state.reconciliation?.items || []).find((candidate) => candidate.id === button.dataset.reconciliationItem);
  if (!item) { showMessage("O resultado da conciliação não está mais disponível. Compare a planilha novamente.", true); return; }
  const alternative = button.dataset.reconciliationAlternative;
  const transactions = alternative === "selected" ? (item.transactions || []) : (item.alternatives?.[Number(alternative)] || []);
  if (!transactions.length) { showMessage("Nenhuma transação foi selecionada para receber a categoria.", true); return; }
  const originalLabel = button.textContent;
  button.disabled = true;
  button.textContent = "Aplicando…";
  try {
    const result = await request("/api/transactions/classification/batch", {
      method: "POST",
      body: JSON.stringify({
        transaction_ids: transactions.map((transaction) => transaction.id),
        expense_category: item.expense_category,
        transaction_category: item.transaction_category,
        transaction_subcategory: item.transaction_subcategory,
      }),
    });
    await loadTransactions({ includeSuggestions: false });
    await runReconciliation();
    const message = `${result.count} ${result.count === 1 ? "transação classificada" : "transações classificadas"} como ${item.category_path}.`;
    $("#reconciliationFeedback").textContent = message;
    showMessage(message);
  } catch (error) {
    button.disabled = false;
    button.textContent = originalLabel;
    $("#reconciliationFeedback").textContent = error.message;
    $("#reconciliationFeedback").classList.add("error");
    showMessage(`Não foi possível aplicar a categoria: ${error.message}`, true);
  }
}

function selectReconciliationFile(file) {
  if (!file || !file.name.toLowerCase().endsWith(".xlsx")) {
    state.reconciliationFile = null;
    $("#runReconciliationBtn").disabled = true;
    $("#reconciliationFileLabel").textContent = "Selecione uma planilha no formato XLSX";
    $("#reconciliationFeedback").textContent = "Somente arquivos .xlsx podem ser comparados.";
    $("#reconciliationFeedback").classList.add("error");
    return;
  }
  state.reconciliationFile = file;
  state.reconciliation = null;
  $("#reconciliationResults").hidden = true;
  $("#runReconciliationBtn").disabled = false;
  $("#reconciliationFileLabel").textContent = `${file.name} · ${Math.max(1, Math.round(file.size / 1024))} KB`;
  $("#reconciliationFeedback").textContent = "Planilha pronta para comparação.";
  $("#reconciliationFeedback").classList.remove("error");
}

async function runReconciliation() {
  if (!state.reconciliationFile) return;
  const button = $("#runReconciliationBtn");
  const worksheet = $("#reconciliationWorksheet").value.trim() || "Listas de itens";
  const year = Number($("#reconciliationYear").value) || new Date().getFullYear();
  const body = new FormData();
  body.append("file", state.reconciliationFile, state.reconciliationFile.name);
  button.disabled = true;
  button.textContent = "Comparando…";
  $("#reconciliationFeedback").textContent = "Lendo categorias, meses e combinações de valores…";
  $("#reconciliationFeedback").classList.remove("error");
  try {
    state.reconciliation = await request(`/api/reconciliation/spreadsheet?worksheet=${encodeURIComponent(worksheet)}&year=${year}`, { method: "POST", body });
    renderReconciliation();
    $("#reconciliationFeedback").textContent = "Comparação concluída. Nenhuma transação foi alterada.";
    showMessage("Planilha comparada com a base canônica da Pluggy.");
  } catch (error) {
    $("#reconciliationFeedback").textContent = error.message;
    $("#reconciliationFeedback").classList.add("error");
    showMessage(`Não foi possível comparar a planilha: ${error.message}`, true);
  } finally {
    button.disabled = false;
    button.textContent = "Comparar com a Pluggy";
  }
}

async function importSheetHistory() {
  $("#importSheetHistoryBtn").disabled = true;
  $("#sheetHistoryResult").textContent = "Lendo a aba de histórico...";
  try {
    const result = await request("/api/import/google-sheet-history", {
      method: "POST",
      body: JSON.stringify({
        worksheet: $("#historyWorksheet").value.trim() || null,
        year: Number($("#historyYear").value) || null,
      }),
    });
    const summary = result.summary || {};
    $("#sheetHistoryResult").textContent = `${summary.entries || 0} componentes lidos · ${summary.inserted || 0} novos · ${summary.updated || 0} atualizados · ${summary.removed || 0} removidos · ${summary.issues || 0} fórmulas para revisar.`;
    showMessage("Histórico do Google Sheets interpretado com idempotência.");
  } catch (error) {
    $("#sheetHistoryResult").textContent = "";
    showMessage(`Não foi possível ler o histórico: ${error.message}`, true);
  } finally { $("#importSheetHistoryBtn").disabled = false; }
}

async function joinSelected() {
  const selectedItems = state.transactions.filter((item) => state.selected.has(item.id));
  if (selectedItems.length < 2) { showMessage("Selecione pelo menos duas transações para juntar.", true); return; }
  const currencies = [...new Set(selectedItems.map((item) => item.currency))];
  const total = selectedItems.reduce((sum, item) => sum + Number(item.amount), 0);
  $("#joinSelectionPreview").innerHTML = `${selectedItems.map((item) => `<div class="dialog-selection-row"><span>${escapeHtml(transactionLabel(item))}</span><strong>${originalAmount(item)}${convertedAmount(item) ? `<small class="amount-original-note">${escapeHtml(convertedAmount(item))} na moeda da conta</small>` : ""}</strong></div>`).join("")}${currencies.length === 1 ? `<div class="dialog-selection-row dialog-selection-total"><span>Valor líquido</span><strong>${amount(total, currencies[0])}</strong></div>` : ""}`;
  $("#joinReferenceAmount").hidden = currencies.length === 1;
  $("#joinReportingAmount").required = currencies.length > 1;
  $("#joinReportingCurrency").required = currencies.length > 1;
  if (currencies.length === 1) $("#joinReportingAmount").value = "";
  $("#joinDescription").value = selectedItems.length === 2 ? `${selectedItems[0].description} (líquido)` : "Transação consolidada";
  setDialogFeedback("joinFeedback", "");
  openActionDialog("joinDialog", "#joinDescription");
}

async function splitSelected() {
  if (state.selected.size !== 1) { showMessage("Selecione exatamente uma transação para separar.", true); return; }
  const id = [...state.selected][0];
  const item = state.transactions.find((entry) => entry.id === id);
  if (!item) { showMessage("A transação selecionada não está mais disponível. Atualize a lista.", true); return; }
  $("#splitTransactionPreview").innerHTML = `<div class="dialog-selection-row"><span>${escapeHtml(transactionLabel(item))}</span><strong>${amount(item.amount)}</strong></div>`;
  $("#splitExpectedTotal").textContent = `O total precisa ser ${amount(Math.abs(Number(item.amount)))}. Informe valores positivos; a direção será preservada.`;
  $("#splitParts").innerHTML = "";
  addSplitPart();
  addSplitPart();
  updateSplitTotal();
  setDialogFeedback("splitFeedback", "");
  openActionDialog("splitDialog", ".split-description");
}

function openActionDialog(id, focusSelector) {
  const dialog = $(`#${id}`);
  dialog.hidden = false;
  document.body.classList.add("dialog-open");
  window.setTimeout(() => dialog.querySelector(focusSelector)?.focus(), 0);
}

function closeActionDialog(id) {
  $(`#${id}`).hidden = true;
  if (!document.querySelector(".action-dialog:not([hidden])")) document.body.classList.remove("dialog-open");
}

function setDialogFeedback(id, message, error = false) {
  const node = $(`#${id}`);
  node.textContent = message;
  node.classList.toggle("error", error);
}

function addSplitPart() {
  const index = $("#splitParts").children.length + 1;
  const row = document.createElement("div");
  row.className = "split-part";
  row.innerHTML = `<label class="field-label">Descrição da parte <input class="split-description" type="text" placeholder="Ex.: Aluguel" aria-label="Descrição da parte ${index}" required /></label><label class="field-label">Valor <input class="split-amount" type="number" min="0.01" step="0.01" inputmode="decimal" placeholder="0,00" aria-label="Valor da parte ${index}" required /></label><button class="split-remove" type="button" aria-label="Remover parte ${index}">×</button>`;
  row.querySelector(".split-remove").addEventListener("click", () => {
    if ($("#splitParts").children.length <= 2) {
      setDialogFeedback("splitFeedback", "A separação precisa ter pelo menos duas partes.", true);
      return;
    }
    row.remove();
    updateSplitTotal();
  });
  row.querySelector(".split-amount").addEventListener("input", updateSplitTotal);
  $("#splitParts").appendChild(row);
}

function updateSplitTotal() {
  const total = [...document.querySelectorAll("#splitParts .split-amount")].reduce((sum, input) => sum + (Number(input.value) || 0), 0);
  $("#splitRunningTotal").textContent = amount(total);
}

async function submitJoin(event) {
  event.preventDefault();
  const selectedItems = state.transactions.filter((item) => state.selected.has(item.id));
  const description = $("#joinDescription").value.trim();
  if (selectedItems.length < 2) { setDialogFeedback("joinFeedback", "A seleção mudou. Escolha novamente pelo menos duas transações.", true); return; }
  if (!description) { setDialogFeedback("joinFeedback", "Informe uma descrição para a transação resultante.", true); return; }
  const button = $("#confirmJoinBtn");
  button.disabled = true;
  button.textContent = "Juntando…";
  setDialogFeedback("joinFeedback", "Processando e preservando as transações originais…");
  try {
    await request("/api/transactions/join", { method: "POST", body: JSON.stringify({ transaction_ids: selectedItems.map((item) => item.id), description, category: null, reporting_amount: $("#joinReportingAmount").value || null, reporting_currency: $("#joinReportingCurrency").value.trim() || null }) });
    state.selected.clear();
    await loadTransactions({ includeSuggestions: false });
    closeActionDialog("joinDialog");
    showMessage("Transações juntadas com sucesso. As originais continuam rastreáveis.");
  } catch (error) {
    const message = `Não foi possível juntar: ${error.message}`;
    setDialogFeedback("joinFeedback", message, true);
    showMessage(message, true);
  } finally {
    button.disabled = false;
    button.textContent = "Juntar transações";
  }
}

async function submitSplit(event) {
  event.preventDefault();
  const id = [...state.selected][0];
  const item = state.transactions.find((entry) => entry.id === id);
  if (!item || state.selected.size !== 1) { setDialogFeedback("splitFeedback", "A seleção mudou. Escolha novamente uma transação.", true); return; }
  const direction = Number(item.amount) < 0 ? -1 : 1;
  const parts = [...document.querySelectorAll("#splitParts .split-part")].map((row) => ({
    description: row.querySelector(".split-description").value.trim(),
    amount: String((Number(row.querySelector(".split-amount").value) || 0) * direction),
    category: null,
  }));
  if (parts.length < 2 || parts.some((part) => !part.description || Number(part.amount) === 0)) { setDialogFeedback("splitFeedback", "Preencha a descrição e um valor maior que zero em todas as partes.", true); return; }
  const informed = parts.reduce((sum, part) => sum + Math.abs(Number(part.amount)), 0);
  const expected = Math.abs(Number(item.amount));
  if (Math.abs(informed - expected) > 0.001) { setDialogFeedback("splitFeedback", `O total informado é ${amount(informed)}, mas precisa ser ${amount(expected)}.`, true); return; }
  const button = $("#confirmSplitBtn");
  button.disabled = true;
  button.textContent = "Separando…";
  setDialogFeedback("splitFeedback", "Criando as partes e preservando a transação original…");
  try {
    await request(`/api/transactions/${id}/split`, { method: "POST", body: JSON.stringify({ parts }) });
    state.selected.clear();
    await loadTransactions({ includeSuggestions: false });
    closeActionDialog("splitDialog");
    showMessage("Transação separada com sucesso. As novas partes estão prontas para categorização.");
  } catch (error) {
    const message = `Não foi possível separar: ${error.message}`;
    setDialogFeedback("splitFeedback", message, true);
    showMessage(message, true);
  } finally {
    button.disabled = false;
    button.textContent = "Separar transação";
  }
}

function transactionsToSyncIds() {
  return state.transactions
    .map((item) => item.id);
}

async function exportToSheets() {
  if (!state.sheetsConfigured) {
    showMessage("Google Sheets não está configurado. Defina GOOGLE_SHEETS_ID e GOOGLE_CREDENTIALS_FILE no .env.", true);
    return;
  }
  const ids = transactionsToSyncIds();
  $("#exportBtn").disabled = true;
  showMessage("Atualizando Google Sheets...");
  try {
    const result = await request("/api/export", { method: "POST", body: JSON.stringify({ transaction_ids: ids }) });
    state.exportPreview = null;
    renderExportPreview();
    await loadTransactions();
    const created = result.sheets_to_create?.length ? ` Abas criadas: ${result.sheets_to_create.join(", ")}.` : "";
    showMessage(`${result.inserted || 0} incluídas e ${result.updated || 0} atualizadas no Google Sheets.${created}`);
  } catch (error) { showMessage(`Não foi possível atualizar o Google Sheets: ${error.message}`, true); }
  finally { $("#exportBtn").disabled = false; }
}

function renderExportPreview() {
  const node = $("#exportPreviewResult");
  const preview = state.exportPreview;
  if (!preview) {
    node.hidden = true;
    node.innerHTML = "";
    return;
  }
  const labels = {
    inserted: { title: "Novas", description: "Serão incluídas na base de transações.", empty: "Nenhuma linha nova." },
    updated: { title: "Atualizadas", description: "Já existem e terão dados alterados.", empty: "Nenhuma linha a atualizar." },
    unchanged: { title: "Sem alteração", description: "Já estão idênticas na planilha.", empty: "Nenhuma linha inalterada." },
  };
  const transactionsById = new Map(state.transactions.map((item) => [item.id, item]));
  const changes = preview.changes || {};
  const list = (key) => (changes[key] || []).map((id) => {
    const item = transactionsById.get(id);
    if (!item) return `<li><strong>Registro já exportado</strong><span>Será sincronizado · ${escapeHtml(id)}</span></li>`;
    return `<li><strong>${escapeHtml(displayDate(item.date))} · ${escapeHtml(item.description)}</strong><span>${escapeHtml(accountLabel(item))} · ${amount(item.amount)}</span></li>`;
  }).join("") || `<li class="muted">${labels[key].empty}</li>`;
  node.hidden = false;
  node.innerHTML = `
    <div class="export-preview-heading">
      <div><span class="step-kicker">PRÉVIA DE SINCRONIZAÇÃO</span><h3>Nenhum dado foi enviado ainda</h3><p>Revise o que será alterado antes de atualizar o Google Sheets.</p></div>
      ${preview.sheets_to_create?.length ? `<span class="badge pending">Criar: ${escapeHtml(preview.sheets_to_create.join(", "))}</span>` : ""}
    </div>
    <div class="export-preview-summary">
      ${Object.entries(labels).map(([key, label]) => `<article><span>${label.title}</span><strong>${preview[key] || 0}</strong><small>${label.description}</small></article>`).join("")}
    </div>
    <div class="export-preview-lists">
      ${Object.entries(labels).map(([key, label]) => `<details ${key !== "unchanged" || (preview[key] || 0) < 10 ? "open" : ""}><summary>${label.title} <span>${preview[key] || 0}</span></summary><ul>${list(key)}</ul></details>`).join("")}
    </div>`;
}

async function previewExport() {
  if (!state.sheetsConfigured) {
    showMessage("Google Sheets não está configurado.", true);
    return;
  }
  const ids = transactionsToSyncIds();
  $("#previewExportBtn").disabled = true;
  try {
    const result = await request("/api/export/preview", { method: "POST", body: JSON.stringify({ transaction_ids: ids }) });
    state.exportPreview = result;
    renderExportPreview();
    showMessage(`Prévia: ${result.inserted || 0} novas, ${result.updated || 0} atualizadas, ${result.unchanged || 0} inalteradas.`);
  } catch (error) { showMessage(`Não foi possível gerar a prévia: ${error.message}`, true); }
  finally { $("#previewExportBtn").disabled = false; }
}

async function testConnections() {
  $("#testConnectionsBtn").disabled = true;
  try {
    const result = await request("/api/settings/test", { method: "POST", body: JSON.stringify({ service: "all" }) });
    const summary = (result.items || []).map((item) => `${item.service}: ${item.message}`).join(" · ");
    $("#settingsStatus").textContent = summary || "Nenhuma conexão configurada.";
    showMessage(summary || "Nenhuma conexão configurada.", result.status === "error");
  } catch (error) { showMessage(`Falha no teste de conexão: ${error.message}`, true); }
  finally { $("#testConnectionsBtn").disabled = false; }
}

async function reauthorizeGoogle() {
  $("#reauthorizeGoogleBtn").disabled = true;
  try {
    await request("/api/settings/google/reauthorize", { method: "POST" });
    showMessage("Google reautorizado com sucesso.");
    await loadHealth();
  } catch (error) { showMessage(`Não foi possível reautorizar o Google: ${error.message}`, true); }
  finally { $("#reauthorizeGoogleBtn").disabled = false; }
}

async function resetSettings() {
  if (!window.confirm("Remover os overrides da aplicação e voltar aos valores do .env?")) return;
  const values = {};
  const secrets = {};
  document.querySelectorAll("[data-setting]").forEach((input) => { values[input.dataset.setting] = null; });
  document.querySelectorAll("[data-secret-setting]").forEach((input) => { secrets[input.dataset.secretSetting] = null; });
  try {
    await request("/api/settings", { method: "PUT", body: JSON.stringify({ values, secrets }) });
    await Promise.all([loadSettings(), loadHealth()]);
    showMessage("Overrides removidos; os valores do .env voltaram a valer.");
  } catch (error) { showMessage(`Não foi possível restaurar o .env: ${error.message}`, true); }
}

$("#startDate").value = yearStart();
$("#endDate").value = today();
restoreReviewPeriod();
$("#reconciliationYear").value = String(new Date().getFullYear());
syncAnalysisPeriodInputs();
$("#sortOrder").addEventListener("change", (event) => { state.sortOrder = event.target.value; renderTable(); renderClassification(); });
$("#syncBtn").addEventListener("click", sync);
$("#bradescoBtn").addEventListener("click", importBradesco);
$("#settingsBtn").addEventListener("click", () => setView("settings"));
$("#generateBtn").addEventListener("click", () => loadTransactions().catch((error) => showMessage(error.message, true)));
$("#startDate").addEventListener("change", saveReviewPeriod);
$("#endDate").addEventListener("change", saveReviewPeriod);
window.addEventListener("pagehide", saveReviewPeriod);
$("#joinBtn").addEventListener("click", joinSelected);
$("#splitBtn").addEventListener("click", splitSelected);
$("#joinForm").addEventListener("submit", submitJoin);
$("#splitForm").addEventListener("submit", submitSplit);
$("#addSplitPartBtn").addEventListener("click", addSplitPart);
document.querySelectorAll("[data-close-dialog]").forEach((button) => button.addEventListener("click", () => closeActionDialog(button.dataset.closeDialog)));
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  document.querySelectorAll(".action-dialog:not([hidden])").forEach((dialog) => closeActionDialog(dialog.id));
});
$("#exportBtn").addEventListener("click", exportToSheets);
$("#previewExportBtn").addEventListener("click", previewExport);
$("#clearBtn").addEventListener("click", () => { state.selected.clear(); renderSummary(); renderTable(); });
$("#selectAll").addEventListener("change", (event) => { visibleTransactions().forEach((item) => event.target.checked ? state.selected.add(item.id) : state.selected.delete(item.id)); renderSummary(); renderTable(); });

function setView(view) {
  const titles = { review: "Transações", detail: "Detalhes da transação", analysis: "Análise financeira", import: "Importar arquivos", sheets: "Planilha", classification: "Categorias", rules: "Regras de classificação", manual: "Novo lançamento", settings: "Configurações" };
  if (!Object.hasOwn(titles, view)) return;
  $("#currentViewTitle").textContent = titles[view];
  $(".summary-grid").hidden = view !== "review";
  document.dispatchEvent(new CustomEvent("finance:view", { detail: view }));
  const url = new URL(location.href); url.searchParams.set("view", view); history.replaceState(null, "", url);

  const views = { review: "#reviewView", detail: "#transactionDetailView", analysis: "#analysisView", import: "#importView", sheets: "#sheetsView", classification: "#classificationView", rules: "#rulesView", manual: "#manualView", settings: "#settingsView" };
  Object.entries(views).forEach(([name, selector]) => { $(selector).hidden = name !== view; });
  if (view === "classification") renderClassification();
  if (view === "analysis") { syncAnalysisPeriodInputs(); loadAnalysis(); }
}

function setSheetsMode(mode) {
  state.sheetsMode = mode;
  document.querySelectorAll("[data-sheets-mode]").forEach((button) => button.classList.toggle("active", button.dataset.sheetsMode === mode));
  document.querySelectorAll("[data-sheets-pane]").forEach((pane) => { pane.hidden = pane.dataset.sheetsPane !== mode; });
}

function resetManualForm() {
  $("#manualForm").reset();
  $("#manualDate").value = today();
  $("#manualDirection").value = "debit";
  $("#manualTemplate").value = "";
  $("#manualTemplateName").value = "";
  showTemplateFeedback("");
  $("#deleteManualTemplateBtn").disabled = true;
}

document.addEventListener("finance:navigate", (event) => setView(event.detail));
setView(new URLSearchParams(location.search).get("view") || "review");
document.querySelectorAll("[data-classification-step]").forEach((tab) => tab.addEventListener("click", () => {
  state.classificationStep = tab.dataset.classificationStep;
  state.classificationSelectedId = null;
  renderClassification();
}));
$("#processPdfsBtn").addEventListener("click", processPdfs);
$("#importLocalBtn").addEventListener("click", processLocalPdfs);
$("#runReconciliationBtn").addEventListener("click", runReconciliation);
$("#reconciliationStatusFilter").addEventListener("change", renderReconciliation);
$("#reconciliationFile").addEventListener("change", (event) => {
  selectReconciliationFile(event.target.files[0]);
  event.target.value = "";
});
$("#reconciliationDropzone").addEventListener("dragover", (event) => { event.preventDefault(); $("#reconciliationDropzone").classList.add("dragover"); });
$("#reconciliationDropzone").addEventListener("dragleave", () => $("#reconciliationDropzone").classList.remove("dragover"));
$("#reconciliationDropzone").addEventListener("drop", (event) => {
  event.preventDefault();
  $("#reconciliationDropzone").classList.remove("dragover");
  selectReconciliationFile(event.dataTransfer.files[0]);
});
$("#refreshClassificationBtn").addEventListener("click", () => loadTransactions().catch((error) => showMessage(error.message, true)));
$("#classificationViewMode").addEventListener("change", (event) => { state.classificationView = event.target.value; state.classificationSelectedId = null; renderClassification(); });
$("#analysisCompareToggle").addEventListener("change", (event) => { state.analysisCompare = event.target.checked; if (state.analysisCompare) setPreviousAnalysisPeriod(); renderAnalysis(); loadAnalysis(); });
document.querySelectorAll("[data-analysis-mode]").forEach((button) => button.addEventListener("click", () => setAnalysisMode(button.dataset.analysisMode)));
$("#analysisRefreshBtn").addEventListener("click", () => loadAnalysis());
$("#analysisPreviousPeriodBtn").addEventListener("click", () => { setPreviousAnalysisPeriod(); loadAnalysis(); });
$("#analysisCompareStart").addEventListener("change", () => { if (state.analysisCompare) loadAnalysis(); });
$("#analysisCompareEnd").addEventListener("change", () => { if (state.analysisCompare) loadAnalysis(); });
$("#analysisStartDate").addEventListener("change", () => applyAnalysisPeriod().catch((error) => showMessage(error.message, true)));
$("#analysisEndDate").addEventListener("change", () => applyAnalysisPeriod().catch((error) => showMessage(error.message, true)));
$("#analysisChartMode").addEventListener("change", (event) => { state.analysisChartMode = event.target.value; saveAnalysisPreferences(); renderAnalysis(); });
document.querySelectorAll("[data-analysis-toggle]").forEach((input) => input.addEventListener("change", (event) => { state.analysisSections[event.target.dataset.analysisToggle] = event.target.checked; saveAnalysisPreferences(); applyAnalysisVisibility(); }));
$("#importSheetHistoryBtn").addEventListener("click", importSheetHistory);
$("#settingsForm").addEventListener("submit", saveSettings);
$("#createBackupBtn").addEventListener("click", createDatabaseBackup);
$("#testConnectionsBtn").addEventListener("click", testConnections);
$("#reauthorizeGoogleBtn").addEventListener("click", reauthorizeGoogle);
$("#resetSettingsBtn").addEventListener("click", resetSettings);
$("#reviewSearch").addEventListener("input", (event) => { state.reviewSearch = event.target.value; renderTable(); });
$("#reviewUnclassifiedOnly").addEventListener("change", (event) => { state.reviewUnclassifiedOnly = event.target.checked; state.selected.clear(); renderTable(); renderSummary(); });
[
  ["#reviewExpenseFilter", "reviewExpenseFilter"],
  ["#reviewTransactionFilter", "reviewTransactionFilter"],
  ["#reviewSubcategoryFilter", "reviewSubcategoryFilter"],
  ["#reviewAccountFilter", "reviewAccountFilter"],
  ["#reviewSourceFilter", "reviewSourceFilter"],
  ["#reviewStatusFilter", "reviewStatusFilter"],
].forEach(([selector, key]) => $(selector).addEventListener("change", (event) => {
  state[key] = event.target.value;
  state.selected.clear();
  renderSummary();
  renderTable();
}));
$("#clearReviewFiltersBtn").addEventListener("click", () => {
  ["reviewExpenseFilter", "reviewTransactionFilter", "reviewSubcategoryFilter", "reviewAccountFilter", "reviewSourceFilter", "reviewStatusFilter"].forEach((key) => { state[key] = ""; });
  state.selected.clear();
  renderReviewFilters();
  renderSummary();
  renderTable();
});
document.querySelectorAll("[data-sheets-mode]").forEach((button) => button.addEventListener("click", () => setSheetsMode(button.dataset.sheetsMode)));
$("#openSheetsSettingsBtn").addEventListener("click", () => setView("settings"));
$("#rulesSearch").addEventListener("input", (event) => { state.rulesSearch = event.target.value; renderRules(); renderExclusionRules(); });
document.querySelectorAll("[data-rules-mode]").forEach((button) => button.addEventListener("click", () => setRulesMode(button.dataset.rulesMode)));
$("#ruleTransactionCategory").addEventListener("change", () => updateRuleExpenseOptions());
$("#ruleExpenseCategory").addEventListener("change", () => updateRuleSubcategoryOptions());
$("#detailRuleTransactionCategory").addEventListener("change", () => updateRuleExpenseOptions("detailRule"));
$("#detailRuleExpenseCategory").addEventListener("change", () => updateRuleSubcategoryOptions("detailRule"));
$("#addRuleConditionBtn").addEventListener("click", () => addRuleCondition("ruleConditions"));
$("#addExclusionRuleConditionBtn").addEventListener("click", () => addRuleCondition("exclusionRuleConditions"));
$("#addDetailRuleConditionBtn").addEventListener("click", () => addRuleCondition("detailRuleConditions"));
$("#cancelRuleEditBtn").addEventListener("click", resetRuleEditor);
$("#cancelExclusionRuleEditBtn").addEventListener("click", resetExclusionRuleEditor);
$("#manualTemplate").addEventListener("change", (event) => applyManualTemplate(event.target.value));
$("#saveManualTemplateBtn").addEventListener("click", saveManualTemplate);
$("#deleteManualTemplateBtn").addEventListener("click", deleteManualTemplate);
$("#detailBackBtn").addEventListener("click", returnToReview);
$("#detailExpenseCategory").addEventListener("change", updateDetailTransactionCategories);
$("#detailTransactionCategory").addEventListener("change", updateDetailSubcategories);
$("#detailClassificationForm").addEventListener("submit", saveDetailClassification);
$("#detailTagsForm").addEventListener("submit", saveDetailTags);
$("#detailExcludeBtn").addEventListener("click", async () => {
  const item = state.transactionDetail?.transaction;
  if (!item) return;
  try {
    await request(`/api/transactions/${item.id}/${item.excluded ? "restore" : "exclude"}`, { method: "POST" });
    await loadTransactions({ includeSuggestions: false });
    await openTransactionDetail(item.id, { preserveScroll: true });
    showDetailFeedback(item.excluded ? "Transação considerada novamente." : "Transação desconsiderada.");
  } catch (error) { showDetailFeedback(error.message, true); }
});
$("#pdfFiles").addEventListener("change", (event) => {
  state.selectedFiles = [...event.target.files].filter((file) => /\.(pdf|csv)$/i.test(file.name));
  renderSelectedFiles();
  event.target.value = "";
});
$("#pdfDropzone").addEventListener("dragover", (event) => { event.preventDefault(); $("#pdfDropzone").classList.add("dragover"); });
$("#pdfDropzone").addEventListener("dragleave", () => $("#pdfDropzone").classList.remove("dragover"));
$("#pdfDropzone").addEventListener("drop", (event) => {
  event.preventDefault();
  $("#pdfDropzone").classList.remove("dragover");
  state.selectedFiles = [...event.dataTransfer.files].filter((file) => /\.(pdf|csv)$/i.test(file.name));
  renderSelectedFiles();
});
$("#manualForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  const payload = Object.fromEntries(form.entries());
  payload.category = payload.category || null;
  const templateSelected = Boolean($("#manualTemplate").value);
  try {
    await request("/api/transactions/manual", { method: "POST", body: JSON.stringify(payload) });
    if (templateSelected) resetManualAmount();
    else resetManualForm();
    setView(templateSelected ? "manual" : "review");
    await loadTransactions({ includeSuggestions: false });
    showMessage(templateSelected ? "Lançamento adicionado. O template continua preenchido para o próximo valor." : "Lançamento manual adicionado.");
  } catch (error) { showMessage(`Não foi possível adicionar: ${error.message}`, true); }
});
$("#ruleForm").addEventListener("submit", (event) => submitRuleForm(event, "rule", "ruleConditions", state.editingRuleId));
$("#exclusionRuleForm").addEventListener("submit", submitExclusionRuleForm);
$("#detailRuleForm").addEventListener("submit", (event) => submitRuleForm(event, "detailRule", "detailRuleConditions"));
resetRuleEditor();
resetExclusionRuleEditor();
resetManualForm();
loadAnalysisPreferences();

async function initialize() {
  await Promise.all([loadHealth(), loadTransactions(), loadCategories(), loadRules(), loadExclusionRules(), loadManualTemplates(), loadAccounts(), loadSettings()]);
  if (document.querySelector('meta[name="financial-api-base"]')) {
    $("#importLocalBtn").hidden = true;
    $(".footer span").textContent = "Backend hospedado · dados no PostgreSQL";
    $("#syncBtn").disabled = !state.pluggyConfigured;
  } else if (state.pluggyConfigured) await sync();
}

initialize().catch((error) => showMessage(error.message, true));
