const PAGE_SIZE = 25;
const state = {
  account: null, registering: false, cart: new Map(), catalog: new Map(), checkoutId: null, checkingOut: false,
  offset: 0, filters: {}, editing: null, toastTimer: null, catalogOffset: 0, catalogSearch: "",
  orderOffset: 0, orderSearch: "", orderStatus: "", accountOffset: 0, accountSearch: "", auditOffset: 0,
  inventoryOffset: 0, resourceOffset: 0, inventoryFilter: {},
};
const roleNames = { admin: "Admin", analyst: "Data analyst", customer: "Customer" };
const orderStatuses = { placed: "Placed", fulfilled: "Fulfilled", cancelled: "Cancelled" };
const isAdmin = () => state.account?.role === "admin";
const isCustomer = () => state.account?.role === "customer";
const staff = () => Boolean(state.account) && !isCustomer();
const $ = (selector) => document.querySelector(selector);

async function request(url, options = {}) {
  const response = await fetch(url, options);
  if (response.status === 204) return null;
  const type = response.headers.get("content-type") || "";
  const body = type.includes("application/json") ? await response.json() : await response.text();
  if (!response.ok) {
    if (response.status === 401 && state.account) showLogin("Your session ended. Sign in again.");
    const detail = Array.isArray(body.detail)
      ? body.detail.map((entry) => `${entry.loc.at(-1)}: ${entry.msg}`).join(" ") : body.detail;
    const error = new Error(detail || `Request failed (${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return body;
}

function submitJson(url, method, data) {
  return request(url, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
}

function fields(form) {
  return Object.fromEntries(new FormData(form));
}

function showToast(message, isError = false) {
  const toast = $("#toast");
  toast.textContent = message;
  toast.classList.toggle("error", isError);
  toast.classList.add("visible");
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => toast.classList.remove("visible"), 3200);
}

function formatNumber(value) {
  return new Intl.NumberFormat().format(Number(value || 0));
}

function queryString(values = {}) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (value !== "" && value !== null && value !== undefined) params.set(key, value);
  }
  return params.toString();
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);
}

function renderTopItems(items) {
  const host = $("#topItemsChart");
  if (!items.length) {
    host.innerHTML = '<div class="empty-state">No product data available.</div>';
    return;
  }
  const width = 520;
  const row = 16;
  const chartHeight = Math.max(170, items.length * row);
  const left = 135;
  const chartWidth = width - left - 36;
  const max = Math.max(...items.map((item) => Number(item.count)), 1);
  const bars = items.map((item, index) => {
    const y = index * row + 5;
    const barWidth = (Number(item.count) / max) * chartWidth;
    const label = escapeHtml(item.item.length > 21 ? `${item.item.slice(0, 20)}…` : item.item);
    return `<text x="${left - 8}" y="${y + 8}" text-anchor="end" class="chart-label">${label}</text>
      <rect x="${left}" y="${y}" width="${chartWidth}" height="8" rx="4" class="bar-bg"/>
      <rect x="${left}" y="${y}" width="${barWidth}" height="8" rx="4" class="bar-fill"/>
      <text x="${left + barWidth + 6}" y="${y + 8}" class="chart-count">${formatNumber(item.count)}</text>`;
  }).join("");
  host.innerHTML = `<svg viewBox="0 0 ${width} ${chartHeight}" role="img" aria-label="Top products by units purchased">${bars}</svg>`;
}

function renderMonthly(monthly) {
  const host = $("#monthlyChart");
  if (!monthly.length) {
    host.innerHTML = '<div class="empty-state">No activity data available.</div>';
    return;
  }
  const width = 520;
  const height = 170;
  const pad = { left: 36, right: 12, top: 16, bottom: 24 };
  const values = monthly.map((entry) => Number(entry.baskets));
  const max = Math.max(...values, 1);
  const usableWidth = width - pad.left - pad.right;
  const usableHeight = height - pad.top - pad.bottom;
  const points = values.map((value, index) => ({
    x: pad.left + (values.length === 1 ? usableWidth / 2 : (index * usableWidth) / (values.length - 1)),
    y: pad.top + usableHeight - (value / max) * usableHeight,
  }));
  const line = points.map((point, index) => `${index ? "L" : "M"}${point.x},${point.y}`).join(" ");
  const area = `${line} L${points.at(-1).x},${pad.top + usableHeight} L${points[0].x},${pad.top + usableHeight} Z`;
  const grid = [0, 1, 2, 3].map((step) => {
    const y = pad.top + (usableHeight * step) / 3;
    return `<line x1="${pad.left}" y1="${y}" x2="${width - pad.right}" y2="${y}" class="grid-line"/>`;
  }).join("");
  const labels = monthly.map((entry, index) => {
    if (monthly.length > 14 && index % 2 !== 0) return "";
    const [year, month] = entry.month.split("-");
    const text = `${new Date(Number(year), Number(month) - 1).toLocaleString("en", { month: "short" })} '${year.slice(-2)}`;
    return `<text x="${points[index].x}" y="${height - 5}" text-anchor="middle" class="chart-label">${text}</text>`;
  }).join("");
  const dots = points.map((point) => `<circle cx="${point.x}" cy="${point.y}" r="3" class="line-dot"/>`).join("");
  host.innerHTML = `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Monthly basket activity">${grid}
    <path d="${area}" class="line-fill"/><path d="${line}" class="line-stroke"/>${dots}${labels}</svg>`;
}

function renderBasketSizes(baskets) {
  const host = $("#basketSizeChart");
  if (!baskets.length) {
    host.innerHTML = '<div class="empty-state">No baskets available.</div>';
    return;
  }
  const counts = new Map();
  for (const group of baskets) {
    const size = Number(group.size);
    counts.set(size, Number(group.baskets));
  }
  const maximum = Math.max(...counts.values());
  host.innerHTML = [...counts.entries()].sort((a, b) => a[0] - b[0]).map(([size, count]) => `
    <div class="size-column" title="${size} products: ${formatNumber(count)} baskets">
      <div class="size-bar-area"><div class="size-bar" style="height:${Math.max(3, (count / maximum) * 70)}%"></div></div>
      <span class="size-label">${size}</span>
    </div>`).join("");
}

async function loadSummary() {
  const data = await request("/api/summary");
  $("#metricBaskets").textContent = formatNumber(data.baskets);
  $("#metricPurchases").textContent = formatNumber(data.total_purchases);
  $("#metricMembers").textContent = formatNumber(data.members);
  $("#memberCaption").textContent = data.synthetic_members
    ? `Includes ${formatNumber(data.synthetic_members)} labelled synthetic client`
    : "Members in historical data";
  $("#metricItems").textContent = formatNumber(data.items);
  renderTopItems(data.top_items);
  renderMonthly(data.monthly_activity);
  renderBasketSizes(data.basket_sizes);
}

async function loadRecords() {
  const params = queryString({ ...state.filters, limit: PAGE_SIZE, offset: state.offset });
  const result = await request(`/api/records?${params}`);
  const body = $("#recordsBody");
  if (!result.records.length) {
    body.innerHTML = emptyRow(isAdmin() ? 5 : 4, "No basket records match these filters.");
  } else {
    body.innerHTML = result.records.map((record) => `
      <tr>
        <td>${record.member_number}${record.is_synthetic ? '<span class="synthetic-badge">demo client</span>' : ""}</td>
        <td>${escapeHtml(record.purchase_date)}</td>
        <td>${escapeHtml(record.item)}</td>
        <td><span class="quantity-pill">${record.quantity}</span></td>
        ${isAdmin() ? `<td><div class="row-actions">
          <button class="table-action" data-action="edit" data-basket="${record.basket_id}" data-item="${record.item_id}" data-member="${record.member_number}" data-date="${escapeHtml(record.purchase_date)}" data-description="${escapeHtml(record.item)}" data-quantity="${record.quantity}" title="Edit record" aria-label="Edit record">✎</button>
          <button class="table-action delete" data-action="delete" data-basket="${record.basket_id}" data-item="${record.item_id}" title="Delete record" aria-label="Delete record">×</button>
        </div></td>` : ""}
      </tr>`).join("");
  }
  const first = result.records.length ? state.offset + 1 : 0;
  const last = state.offset + result.records.length;
  $("#recordCount").textContent = `Showing ${first}–${last} records in this view`;
  $("#pageNumber").textContent = String(Math.floor(state.offset / PAGE_SIZE) + 1);
  $("#previousPage").disabled = state.offset === 0;
  $("#nextPage").disabled = result.records.length < PAGE_SIZE;
}

async function loadProducts() {
  const data = await request("/api/items");
  $("#productSuggestions").innerHTML = data.items.map((item) => `<option value="${escapeHtml(item)}"></option>`).join("");
}

async function loadCatalog() {
  const params = queryString({ search: state.catalogSearch, limit: 10, offset: state.catalogOffset });
  const result = await request(`/api/catalog?${params}`);
  state.catalog = new Map(result.products.map((product) => [product.product_id, product]));
  $("#catalogBody").innerHTML = result.products.map((product) => {
    const status = !product.active ? "Inactive" : product.stock ? `${formatNumber(product.stock)} in stock` : "Out of stock";
    const edit = `<td><div class="row-actions"><button class="button button-light small-button" data-edit-product="${product.product_id}">Edit</button>
      <button class="button button-light small-button" data-inventory-product="${product.product_id}">Stock history</button></div></td>`;
    const add = `<td><button class="button button-green small-button" data-add-product="${product.product_id}" ${product.stock ? "" : "disabled"}>Add to basket</button></td>`;
    return `<tr><td><strong>${escapeHtml(product.product_name)}</strong>${product.variant ? `<small class="secondary-cell">${escapeHtml(product.variant)}</small>` : ""}</td>
      <td>${escapeHtml(product.brand || "—")}</td><td>${escapeHtml(product.category || "—")}</td><td>${escapeHtml(product.pack_sizes || "—")}</td>
      <td><span class="stock-status ${product.active && product.stock ? "in-stock" : ""}">${status}</span></td>
      ${isAdmin() ? edit : isCustomer() ? add : ""}</tr>`;
  }).join("") || emptyRow(isAdmin() || isCustomer() ? 6 : 5, "No products match this search.");
  const first = result.products.length ? state.catalogOffset + 1 : 0;
  const last = state.catalogOffset + result.products.length;
  $("#catalogRange").textContent = `Showing ${first}–${last} of ${formatNumber(result.total)} products`;
  $("#catalogPage").textContent = String(Math.floor(state.catalogOffset / 10) + 1);
  $("#catalogPrevious").disabled = state.catalogOffset === 0;
  $("#catalogNext").disabled = state.catalogOffset + result.products.length >= result.total;
}

async function loadAnalytics() {
  await Promise.all([loadSummary(), loadRecords(), loadProducts()]);
}

function recordDialog(record = null) {
  const dialog = $("#recordDialog");
  const form = $("#recordForm");
  state.editing = record;
  $("#dialogTitle").textContent = record ? "Edit basket record" : "Add a record";
  form.elements.member_number.value = record?.member || "";
  form.elements.purchase_date.value = record?.date || new Date().toISOString().slice(0, 10);
  form.elements.item.value = record?.description || "";
  form.elements.quantity.value = record?.quantity || 1;
  dialog.showModal();
}

$("#filters").addEventListener("submit", async (event) => {
  event.preventDefault();
  state.filters = Object.fromEntries(new FormData(event.currentTarget).entries());
  state.offset = 0;
  try { await loadRecords(); } catch (error) { showToast(error.message, true); }
});

$("#clearFilters").addEventListener("click", async () => {
  $("#filters").reset();
  state.filters = {};
  state.offset = 0;
  try { await loadRecords(); } catch (error) { showToast(error.message, true); }
});

$("#previousPage").addEventListener("click", async () => {
  state.offset = Math.max(0, state.offset - PAGE_SIZE);
  try { await loadRecords(); } catch (error) { showToast(error.message, true); }
});

$("#nextPage").addEventListener("click", async () => {
  state.offset += PAGE_SIZE;
  try { await loadRecords(); } catch (error) {
    state.offset = Math.max(0, state.offset - PAGE_SIZE);
    showToast(error.message, true);
  }
});

$("#addRecordButton").addEventListener("click", () => recordDialog());
$("#cancelRecord").addEventListener("click", () => $("#recordDialog").close());

$("#recordForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const record = Object.fromEntries(new FormData(form).entries());
  record.member_number = Number(record.member_number);
  record.quantity = Number(record.quantity);
  const editing = state.editing;
  try {
    if (editing) {
      await request(`/api/records/${editing.basket}/${editing.item}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          member_number: record.member_number,
          purchase_date: record.purchase_date,
          item: record.item,
          quantity: record.quantity,
        }),
      });
    } else {
      await request("/api/records", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(record),
      });
    }
    $("#recordDialog").close();
    state.offset = 0;
    await loadAnalytics();
    showToast(editing ? "Basket record updated." : "Basket record added.");
  } catch (error) {
    showToast(error.message, true);
  }
});

$("#recordsBody").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const action = button.dataset.action;
  const basket = Number(button.dataset.basket);
  const item = Number(button.dataset.item);
  if (action === "edit") {
    recordDialog({
      basket,
      item,
      member: button.dataset.member,
      date: button.dataset.date,
      description: button.dataset.description,
      quantity: button.dataset.quantity,
    });
    return;
  }
  if (!window.confirm("Delete this product from the basket?")) return;
  try {
    await request(`/api/records/${basket}/${item}`, { method: "DELETE" });
    await loadAnalytics();
    showToast("Basket record deleted.");
  } catch (error) {
    showToast(error.message, true);
  }
});

$("#relatedForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const item = new FormData(event.currentTarget).get("item").trim();
  const host = $("#relatedResults");
  host.innerHTML = '<span class="muted-hint">Looking through baskets…</span>';
  try {
    const data = await request(`/api/related?${queryString({ item })}`);
    if (!data.recommendations.length) {
      host.innerHTML = '<span class="muted-hint">No basket relationships found for this item. Try a product from the dataset.</span>';
      return;
    }
    host.innerHTML = `<ol>${data.recommendations.map((match, index) => `
      <li><span class="related-rank">${String(index + 1).padStart(2, "0")}</span>
      <span class="related-item">${escapeHtml(match.item)}</span>
      <span class="related-count">${formatNumber(match.basket_count)} shared baskets</span></li>`).join("")}</ol>`;
  } catch (error) {
    host.innerHTML = `<span class="muted-hint">${escapeHtml(error.message)}</span>`;
  }
});

$("#askForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const question = new FormData(form).get("question").trim();
  const host = $("#assistantAnswer");
  host.textContent = "Looking through products and basket data…";
  try {
    const data = await request("/api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
    });
    const sources = [...new Set(data.sources.map((source) => source.source))];
    const attribution = sources.length ? `\n\n${data.ai_generated ? "Summarized from" : "Source"} · ${sources.join(" and ")}` : "";
    host.textContent = data.answer + attribution;
  } catch (error) {
    host.textContent = error.message;
    showToast(error.message, true);
  }
});

$("#catalogSearchForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  state.catalogSearch = new FormData(event.currentTarget).get("search").trim();
  state.catalogOffset = 0;
  try { await loadCatalog(); } catch (error) { showToast(error.message, true); }
});

$("#clearCatalogSearch").addEventListener("click", async () => {
  $("#catalogSearchForm").reset();
  state.catalogSearch = "";
  state.catalogOffset = 0;
  try { await loadCatalog(); } catch (error) { showToast(error.message, true); }
});

$("#catalogPrevious").addEventListener("click", async () => {
  state.catalogOffset = Math.max(0, state.catalogOffset - 10);
  try { await loadCatalog(); } catch (error) { showToast(error.message, true); }
});

$("#catalogNext").addEventListener("click", async () => {
  state.catalogOffset += 10;
  try { await loadCatalog(); } catch (error) {
    state.catalogOffset = Math.max(0, state.catalogOffset - 10);
    showToast(error.message, true);
  }
});

for (const [button, extension] of [["#exportButton", "csv"], ["#excelButton", "xlsx"]]) {
  $(button).addEventListener("click", (event) => {
    const query = queryString(state.filters);
    event.currentTarget.href = `/api/export.${extension}${query ? `?${query}` : ""}`;
  });
}

function emptyRow(columns, message) {
  return `<tr><td colspan="${columns}" class="empty-state">${escapeHtml(message)}</td></tr>`;
}

function showLogin(message = "") {
  state.account = null;
  state.cart.clear();
  state.catalog.clear();
  state.checkoutId = null;
  state.catalogOffset = state.offset = state.orderOffset = state.accountOffset = state.auditOffset = 0;
  state.inventoryOffset = state.resourceOffset = 0;
  state.filters = {};
  state.inventoryFilter = {};
  state.catalogSearch = state.orderSearch = state.orderStatus = state.accountSearch = "";
  for (const selector of ["#recordsBody", "#productSuggestions", "#catalogBody", "#cartItems", "#orderRows", "#accountRows", "#auditRows", "#inventoryRows", "#resourceRows", "#relatedResults", "#assistantAnswer"]) {
    $(selector).textContent = "";
  }
  document.querySelectorAll("dialog[open]").forEach((dialog) => dialog.close());
  for (const selector of ["#filters", "#catalogSearchForm", "#orderSearch", "#accountSearch", "#askForm", "#relatedForm", "#authForm"]) $(selector).reset();
  $("#dashboard").hidden = true;
  $("#sidebar").hidden = true;
  $("#authPage").hidden = false;
  setRegistration(false);
  $("#authMessage").textContent = message;
  $("#authForm").elements.username.focus();
}

function setRegistration(enabled) {
  state.registering = enabled;
  $("#authTitle").textContent = enabled ? "Create an account" : "Sign in";
  $("#authSubmit").textContent = enabled ? "Create account" : "Sign in";
  $("#authToggle").textContent = enabled ? "Back to sign in" : "Create customer account";
  const password = $("#authForm").elements.password;
  password.minLength = enabled ? 12 : 1;
  password.autocomplete = enabled ? "new-password" : "current-password";
  $("#authMessage").textContent = enabled ? "Use 3–32 characters for your username and at least 12 for your password." : "";
}

async function showDashboard(account) {
  state.account = account;
  $("#authPage").hidden = true;
  $("#authForm").reset();
  $("#profileUsername").textContent = account.username;
  $("#profileRole").textContent = roleNames[account.role];
  $("#workspaceLabel").textContent = isCustomer() ? "SHOP" : "WORKSPACE";
  $("#workspaceTitle").textContent = isCustomer() ? "Market Basket" : "Market Basket workspace";
  $("#ordersNav").textContent = isCustomer() ? "My orders" : "Customer orders";
  $("#orderTitle").textContent = isCustomer() ? "My orders" : "Customer orders";
  document.querySelectorAll("[data-access]").forEach((element) => {
    const access = element.dataset.access;
    element.hidden = !({ admin: isAdmin(), staff: staff(), customer: isCustomer(), shop: isAdmin() || isCustomer() })[access];
  });
  const first = location.hash && [...document.querySelectorAll(".nav-link:not([hidden])")].find((link) => link.hash === location.hash);
  setNav(first?.hash || (isCustomer() ? "#catalog" : "#overview"));
  $("#dashboard").hidden = false;
  $("#sidebar").hidden = false;
  if (first) document.getElementById(first.hash.slice(1))?.scrollIntoView();
  renderCart();
  const jobs = [loadCatalog(), loadOrders()];
  if (staff()) jobs.push(loadAnalytics(), loadOrderMetrics());
  if (isAdmin()) jobs.push(loadAccounts(), loadAudit(), loadInventory(), loadResources());
  const results = await Promise.allSettled(jobs);
  for (const result of results) if (result.status === "rejected") showToast(result.reason.message, true);
}

function setNav(hash) {
  document.querySelectorAll(".nav-link").forEach((link) => link.classList.toggle("active", link.hash === hash));
}
window.addEventListener("hashchange", () => setNav(location.hash));

$("#authToggle").addEventListener("click", () => setRegistration(!state.registering));
$("#authForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = $("#authSubmit");
  button.disabled = true;
  const credentials = fields(event.currentTarget);
  try {
    if (state.registering) await submitJson("/api/auth/register", "POST", credentials);
    await showDashboard(await submitJson("/api/auth/login", "POST", credentials));
  } catch (error) {
    $("#authMessage").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

$("#signOutButton").addEventListener("click", async () => {
  try {
    await request("/api/auth/logout", { method: "POST" });
    showLogin();
  } catch (error) { showToast(error.message, true); }
});

$("#passwordButton").addEventListener("click", () => {
  $("#passwordForm").reset();
  $("#passwordForm .form-message").textContent = "";
  $("#passwordDialog").showModal();
});

$("#passwordForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  await runForm(form, async () => {
    await submitJson("/api/auth/password", "POST", fields(form));
    showLogin("Password updated. Sign in with your new password.");
  });
});

function renderCart() {
  const cart = [...state.cart.values()];
  const count = cart.reduce((total, line) => total + line.quantity, 0);
  $("#cartNavCount").textContent = count ? `(${count})` : "";
  $("#cartStatus").textContent = count ? `${count} ${count === 1 ? "unit" : "units"} in your basket.` : "Add a product from the catalog.";
  $("#cartItems").innerHTML = cart.map((line) => `<div class="cart-line">
    <strong>${escapeHtml(line.product_name)}</strong><label>Quantity<input type="number" min="1" max="1000" value="${line.quantity}" data-quantity="${line.product_id}" ${state.checkingOut ? "disabled" : ""}></label>
    <button class="button button-light small-button" data-remove-product="${line.product_id}" ${state.checkingOut ? "disabled" : ""}>Remove</button></div>`).join("");
  $("#checkoutButton").disabled = !count || state.checkingOut;
}

$("#catalogBody").addEventListener("click", (event) => {
  const edit = event.target.closest("[data-edit-product]");
  if (edit) return openProduct(state.catalog.get(Number(edit.dataset.editProduct)));
  const history = event.target.closest("[data-inventory-product]");
  if (history) {
    const product = state.catalog.get(Number(history.dataset.inventoryProduct));
    setInventoryFilter({ product_id: product.product_id }, product.product_name);
    return;
  }
  const add = event.target.closest("[data-add-product]");
  if (!add || state.checkingOut) return;
  const product = state.catalog.get(Number(add.dataset.addProduct));
  const quantity = (state.cart.get(product.product_id)?.quantity || 0) + 1;
  if (quantity > Math.min(1000, product.stock)) return showToast("You’ve reached the available quantity for this product.", true);
  if (!state.cart.has(product.product_id) && state.cart.size >= 50) return showToast("A basket can contain up to 50 different products.", true);
  state.cart.set(product.product_id, { product_id: product.product_id, product_name: product.product_name, quantity });
  state.checkoutId = null;
  renderCart();
  showToast(`${product.product_name} added to your basket.`);
});

$("#cartItems").addEventListener("change", (event) => {
  const input = event.target.closest("[data-quantity]");
  if (!input) return;
  const line = state.cart.get(Number(input.dataset.quantity));
  if (input.value && input.checkValidity()) {
    line.quantity = Number(input.value);
    state.checkoutId = null;
    renderCart();
  } else {
    input.value = line.quantity;
    showToast("Enter a whole number from 1 to 1,000.", true);
  }
});

$("#cartItems").addEventListener("click", (event) => {
  const button = event.target.closest("[data-remove-product]");
  if (!button) return;
  state.cart.delete(Number(button.dataset.removeProduct));
  state.checkoutId = null;
  renderCart();
});

$("#checkoutButton").addEventListener("click", async () => {
  state.checkingOut = true;
  renderCart();
  try {
    state.checkoutId ||= crypto.randomUUID();
    const items = [...state.cart.values()].map(({ product_id, quantity }) => ({ product_id, quantity }));
    const order = await submitJson("/api/orders", "POST", { request_id: state.checkoutId, items });
    state.cart.clear();
    state.checkoutId = null;
    state.orderOffset = 0;
    state.orderStatus = "";
    $("#orderSearch").elements.status.value = "";
    showToast(`Order ${order.id.slice(0, 8)} placed.`);
    location.hash = "orderHistory";
    await Promise.all([loadCatalog(), loadOrders()]);
  } catch (error) {
    showToast(error.message, true);
  } finally {
    state.checkingOut = false;
    renderCart();
  }
});

function formattedDate(value) {
  return new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function setPager(name, offset, count) {
  $(`#${name}Page`).textContent = count ? `Showing ${offset + 1}–${offset + count}` : "No results";
  $(`#${name}Previous`).disabled = offset === 0;
  $(`#${name}Next`).disabled = count < PAGE_SIZE;
}

async function loadOrders() {
  const path = isCustomer() ? "/api/orders/me" : "/api/orders";
  const params = queryString({ username: state.orderSearch, status: state.orderStatus, offset: state.orderOffset, limit: PAGE_SIZE });
  const { orders } = await request(`${path}?${params}`);
  $("#orderRows").innerHTML = orders.map((order) => {
    const id = escapeHtml(order.id);
    const date = order.status_updated_at ? ` title="Updated ${escapeHtml(formattedDate(order.status_updated_at))}"` : "";
    const status = `<span class="stock-status ${order.status === "cancelled" ? "" : "in-stock"}"${date}>${orderStatuses[order.status]}</span>`;
    const actions = order.status === "placed" ? `<button class="button button-light small-button" data-order-update="fulfilled" data-order-id="${id}">Fulfill</button>
      <button class="button button-light small-button" data-order-update="cancelled" data-order-id="${id}">Cancel</button>` : "";
    return `<tr><td><code title="${id}">${id.slice(0, 8)}</code></td>
      ${staff() ? `<td>${escapeHtml(order.username)}</td>` : ""}<td>${escapeHtml(formattedDate(order.created_at))}</td><td>${status}</td>
      <td>${order.items.map((line) => `${escapeHtml(line.product_name)} × ${formatNumber(line.quantity)}`).join("<br>")}</td>
      ${isAdmin() ? `<td><div class="row-actions">${actions}<button class="button button-light small-button" data-stock-order="${id}">Stock history</button></div></td>` : ""}</tr>`;
  }).join("") || emptyRow(isAdmin() ? 6 : staff() ? 5 : 4, "No orders to show.");
  setPager("order", state.orderOffset, orders.length);
}

$("#orderSearch").addEventListener("submit", async (event) => {
  event.preventDefault();
  const { username, status } = fields(event.currentTarget);
  state.orderSearch = isCustomer() ? "" : username.trim();
  state.orderStatus = status;
  state.orderOffset = 0;
  try { await loadOrders(); } catch (error) { showToast(error.message, true); }
});

$("#orderRows").addEventListener("click", async (event) => {
  const history = event.target.closest("[data-stock-order]");
  if (history) {
    setInventoryFilter({ order_id: history.dataset.stockOrder }, `Order ${history.dataset.stockOrder.slice(0, 8)}`);
    return;
  }
  const button = event.target.closest("[data-order-update]");
  if (!button) return;
  const { orderId, orderUpdate } = button.dataset;
  if (orderUpdate === "cancelled" && !window.confirm("Cancel this order and return its items to stock?")) return;
  button.disabled = true;
  try {
    await submitJson(`/api/admin/orders/${orderId}`, "PATCH", { status: orderUpdate });
    state.orderOffset = 0;
    await Promise.all([loadOrders(), loadOrderMetrics(), loadCatalog(), loadInventory()]);
    showToast(orderUpdate === "cancelled" ? "Order cancelled and stock returned." : "Order fulfilled.");
  } catch (error) { showToast(error.message, true); }
  finally { button.disabled = false; }
});

async function loadOrderMetrics() {
  const data = await request("/api/orders/summary");
  $("#orderMetrics").innerHTML = [["Placed", data.placed], ["Fulfilled", data.fulfilled], ["Cancelled", data.cancelled], ["Units ordered", data.units]]
    .map(([label, value]) => `<div><strong>${formatNumber(value)}</strong><span>${label}</span></div>`).join("");
  const ranking = (values, label, count, unit) => values.map((entry) => `<div class="ranking-line"><span>${escapeHtml(entry[label])}</span><strong>${formatNumber(entry[count])} ${unit}</strong></div>`).join("")
    || '<p class="muted-hint">No orders yet.</p>';
  $("#orderTop").innerHTML = ranking(data.top_items.slice(0, 5), "item", "units", "units");
  $("#orderDays").innerHTML = ranking(data.daily_activity.slice(-7).reverse(), "day", "orders", "orders");
}

async function loadAccounts() {
  const { accounts } = await request(`/api/admin/accounts?${queryString({ search: state.accountSearch, offset: state.accountOffset, limit: PAGE_SIZE })}`);
  state.accounts = new Map(accounts.map((entry) => [entry.id, entry]));
  $("#accountRows").innerHTML = accounts.map((entry) => `<tr><td><strong>${escapeHtml(entry.username)}</strong></td>
    <td>${roleNames[entry.role]}</td><td><span class="stock-status ${entry.blocked ? "" : "in-stock"}">${entry.blocked ? "Blocked" : "Active"}</span></td>
    <td>${entry.id === state.account.id ? "Your account" : `<button class="button button-light small-button" data-account="${escapeHtml(entry.id)}">Edit access</button>`}</td></tr>`).join("")
    || emptyRow(4, "No accounts match this search.");
  setPager("account", state.accountOffset, accounts.length);
}

async function loadAudit() {
  const { events } = await request(`/api/admin/audit?limit=${PAGE_SIZE}&offset=${state.auditOffset}`);
  const labels = { account_created: "Account created", access_changed: "Access changed", admin_bootstrapped: "Admin set up" };
  $("#auditRows").innerHTML = events.map((entry) => `<tr><td>${escapeHtml(formattedDate(entry.created_at))}</td>
    <td>${escapeHtml(labels[entry.action] || entry.action)}</td><td>${escapeHtml(entry.actor || "Setup command")}</td>
    <td>${escapeHtml(entry.target || "—")}</td><td>${escapeHtml(entry.detail || "—")}</td></tr>`).join("") || emptyRow(5, "No account activity yet.");
  setPager("audit", state.auditOffset, events.length);
}

async function loadInventory() {
  const query = queryString({ ...state.inventoryFilter, limit: PAGE_SIZE, offset: state.inventoryOffset });
  const { movements } = await request(`/api/admin/resources/inventory?${query}`);
  const labels = { opening_balance: "Opening balance", stock_adjustment: "Stock adjustment", order_placed: "Order placed", order_cancelled: "Order cancelled" };
  $("#inventoryRows").innerHTML = movements.map((entry) => `<tr><td>${escapeHtml(formattedDate(entry.created_at))}</td>
    <td>${escapeHtml(entry.product_name)}</td><td>${labels[entry.kind]}</td><td>${entry.change > 0 ? "+" : ""}${formatNumber(entry.change)}</td>
    <td>${formatNumber(entry.stock_after)}</td><td>${escapeHtml(entry.actor || "System")}</td>
    <td>${entry.order_id ? `<code title="${escapeHtml(entry.order_id)}">${escapeHtml(entry.order_id.slice(0, 8))}</code>` : "—"}</td></tr>`).join("")
    || emptyRow(7, "No inventory movements to show.");
  const filtered = Object.keys(state.inventoryFilter).length > 0;
  $("#clearInventoryFilter").hidden = !filtered;
  $("#inventoryFilterLabel").hidden = !filtered;
  setPager("inventory", state.inventoryOffset, movements.length);
}

function setInventoryFilter(filter, label = "") {
  state.inventoryFilter = filter;
  state.inventoryOffset = 0;
  $("#inventoryFilterLabel").textContent = label;
  location.hash = "resourceHistory";
  loadInventory().catch((error) => showToast(error.message, true));
}

$("#clearInventoryFilter").addEventListener("click", () => setInventoryFilter({}));

async function loadResources() {
  const { loads } = await request(`/api/admin/resources/imports?limit=${PAGE_SIZE}&offset=${state.resourceOffset}`);
  $("#resourceRows").innerHTML = loads.map((entry) => `<tr><td>${escapeHtml(formattedDate(entry.created_at))}</td>
    <td>${entry.resource === "catalog" ? "Product catalog" : "Historical baskets"}</td>
    <td>${escapeHtml(entry.source)}${entry.is_baseline ? '<small class="secondary-cell">Initial snapshot</small>' : ""}</td>
    <td>${formatNumber(entry.rows_written)}</td><td>${entry.is_baseline ? "—" : formatNumber(entry.skipped_rows)}</td>
    <td>${escapeHtml(entry.actor || "System")}</td></tr>`).join("") || emptyRow(6, "No dataset loads recorded.");
  setPager("resource", state.resourceOffset, loads.length);
}

function pageEvents(name, load) {
  for (const [direction, step] of [["Previous", -PAGE_SIZE], ["Next", PAGE_SIZE]]) {
    $(`#${name}${direction}`).addEventListener("click", async () => {
      const key = `${name}Offset`;
      const previous = state[key];
      state[key] = Math.max(0, previous + step);
      try { await load(); } catch (error) {
        state[key] = previous;
        showToast(error.message, true);
      }
    });
  }
}
pageEvents("order", loadOrders);
pageEvents("account", loadAccounts);
pageEvents("audit", loadAudit);
pageEvents("inventory", loadInventory);
pageEvents("resource", loadResources);

$("#accountSearch").addEventListener("submit", async (event) => {
  event.preventDefault();
  state.accountSearch = fields(event.currentTarget).search.trim();
  state.accountOffset = 0;
  try { await loadAccounts(); } catch (error) { showToast(error.message, true); }
});

async function runForm(form, submit) {
  const button = form.querySelector("button:not([type=button])");
  const message = form.querySelector(".form-message");
  if (message) message.textContent = "";
  button.disabled = true;
  try { await submit(); } catch (error) {
    if (message) message.textContent = error.message;
    else showToast(error.message, true);
  } finally { button.disabled = false; }
}

function openAccount(account) {
  const form = $("#accountForm");
  form.reset();
  form.dataset.id = account?.id || "";
  $("#accountDialogTitle").textContent = account ? `Edit access for ${account.username}` : "Create account";
  for (const [label, input, editing] of [["Name", "username", false], ["Password", "password", false], ["Status", "status", true], ["Reason", "reason", true]]) {
    const show = Boolean(account) === editing;
    $(`#account${label}Label`).hidden = !show;
    form.elements[input].disabled = !show;
    form.elements[input].required = show;
  }
  form.elements.role.value = account?.role || "customer";
  form.elements.status.value = account?.blocked ? "blocked" : "active";
  $("#accountForm .form-message").textContent = "";
  $("#accountDialog").showModal();
}

$("#createAccount").addEventListener("click", () => openAccount());
$("#accountRows").addEventListener("click", (event) => {
  const button = event.target.closest("[data-account]");
  if (button) openAccount(state.accounts.get(button.dataset.account));
});
$("#accountForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  await runForm(form, async () => {
    const id = form.dataset.id;
    const { status, ...data } = fields(form);
    if (id) await submitJson(`/api/admin/accounts/${id}`, "PATCH", { ...data, blocked: status === "blocked" });
    else await submitJson("/api/admin/accounts", "POST", data);
    $("#accountDialog").close();
    state.auditOffset = 0;
    await Promise.all([loadAccounts(), loadAudit()]);
    showToast(id ? "Account access updated." : "Account created.");
  });
});

function openProduct(product) {
  const form = $("#productForm");
  form.reset();
  form.dataset.id = product?.product_id || "";
  form.dataset.stock = product?.stock ?? 0;
  for (const input of form.querySelectorAll("input")) input.value = product?.[input.name] ?? input.defaultValue;
  form.elements.status.value = product?.active === false ? "inactive" : "active";
  $("#productDialogTitle").textContent = product ? "Edit product" : "Add product";
  $("#productForm .form-message").textContent = "";
  $("#productDialog").showModal();
}
$("#addProduct").addEventListener("click", () => openProduct());
$("#productForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  await runForm(form, async () => {
    const { status, stock, ...data } = fields(form);
    const id = form.dataset.id;
    data.active = status === "active";
    if (!id || Number(stock) !== Number(form.dataset.stock)) data.stock = Number(stock);
    if (id && "stock" in data) data.expected_stock = Number(form.dataset.stock);
    await submitJson(id ? `/api/admin/catalog/${id}` : "/api/admin/catalog", id ? "PATCH" : "POST", data);
    $("#productDialog").close();
    state.inventoryOffset = 0;
    await Promise.all([loadCatalog(), loadInventory()]);
    showToast(id ? "Product updated." : "Product added.");
  });
});

function importMessage(result) {
  return result.report
    ? `${formatNumber(result.report.cleaned_rows)} basket rows imported. ${formatNumber(result.report.rejected_rows)} rejected.`
    : `${formatNumber(result.imported_products)} catalog products imported. ${formatNumber(result.skipped_rows)} rows skipped.`;
}

for (const [selector, path, basket] of [["#basketImport", "/api/admin/baskets/import", true], ["#catalogImport", "/api/admin/catalog/import", false]]) {
  $(selector).addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const file = form.elements.file.files[0];
    if (!file) return;
    if (basket && !window.confirm("Replace the current historical basket dataset with this CSV?")) return;
    await runForm(form, async () => {
      const result = await request(path, {
        method: "PUT", headers: { "Content-Type": "text/csv", "X-Source-Name": encodeURIComponent(file.name) }, body: file,
      });
      form.reset();
      state.offset = 0;
      state.resourceOffset = 0;
      await Promise.all([loadResources(), ...(basket ? [loadAnalytics()] : [loadCatalog(), loadInventory()])]);
      showToast(importMessage(result));
    });
  });
}

for (const [selector, path, basket] of [["#refreshButton", "/api/import", true], ["#sampleCatalog", "/api/admin/catalog/sample", false], ["#googleCatalog", "/api/admin/catalog/google-sheet", false]]) {
  $(selector).addEventListener("click", async (event) => {
    const button = event.currentTarget;
    if (basket && !window.confirm("Replace the historical basket dataset with the bundled sample?")) return;
    button.disabled = true;
    try {
      const result = await request(path, { method: "POST" });
      state.offset = 0;
      state.resourceOffset = 0;
      await Promise.all([loadResources(), ...(basket ? [loadAnalytics()] : [loadCatalog(), loadInventory()])]);
      showToast(importMessage(result));
    } catch (error) { showToast(error.message, true); }
    finally { button.disabled = false; }
  });
}

async function initialize() {
  try {
    const config = await request("/api/status");
    $("#authToggle").hidden = !config.allow_registration;
    $("#googleCatalog").hidden = !config.google_catalog_configured;
    try { await showDashboard(await request("/api/auth/me")); }
    catch (error) { showLogin(error.status === 401 ? "" : error.message); }
  } catch (error) { showLogin(error.message); }
}

initialize();
