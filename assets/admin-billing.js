'use strict';

const billingLabels = {
  pending: 'در انتظار', verified: 'تأییدشده', failed: 'ناموفق', refunded: 'وجه برگشت داده شده',
  active: 'فعال', expired: 'منقضی', revoked: 'لغوشده', grant: 'ثبت اشتراک دستی', revoke: 'لغو اشتراک',
};
const billingViews = {
  payments: { title: 'پرداخت‌ها', note: 'واریز دستی پس از بررسی بانکی، از بخش اشتراک‌ها ثبت می‌شود. این پنل وجهی دریافت یا مسترد نمی‌کند و زرین‌پال متصل نیست.',
    columns: ['شناسهٔ پرداخت', 'کاربر', 'مبلغ (ریال)', 'وضعیت', 'روش', 'شمارهٔ پیگیری', 'اشتراک', 'تاریخ ثبت', 'تاریخ تأیید'],
    states: ['pending', 'verified', 'failed', 'refunded'] },
  subscriptions: { title: 'اشتراک‌ها', note: 'ViPS تا زمان انقضا یا لغو، تحلیل نامحدود دارد. ثبت اشتراک بدون درج واریز، پرداختی در گزارش ایجاد نمی‌کند.',
    columns: ['شناسهٔ اشتراک', 'کاربر', 'پلن', 'وضعیت', 'شروع', 'پایان', 'منبع', 'عملیات'],
    states: ['active', 'expired', 'revoked'] },
  audit: { title: 'گزارش اقدامات اشتراک', note: 'ثبت و لغو اشتراک همراه با نام مدیر، دلیل و زمان نگه داشته می‌شود.',
    columns: ['شناسهٔ اشتراک', 'مدیر', 'عملیات', 'دلیل', 'تاریخ'], states: [] },
};
const billingTabs = [...document.querySelectorAll('[data-view]')];
let billingView = 'users';
let billingRequest;
let billingWrite;
let billingCursors = [null];
let billingNext = null;
let revokeId = null;

function closeRevoke() {
  revokeId = null;
  byId('revoke-subscription').hidden = true;
  byId('revoke-subscription').reset();
}

function syncGrantPayment() {
  const paid = byId('grant-paid').checked;
  byId('grant-payment').hidden = !paid;
  byId('grant-amount').disabled = byId('grant-reference').disabled = !paid;
}

function resetGrant() {
  byId('grant-subscription').reset();
  syncGrantPayment();
}

function resetBilling() {
  billingRequest?.abort();
  billingWrite?.abort();
  billingRequest = billingWrite = undefined;
  resetGrant();
  selectBilling('users');
}

function selectBilling(view) {
  billingRequest?.abort();
  billingRequest = undefined;
  billingView = view;
  billingCursors = [null];
  billingNext = null;
  billingTabs.forEach((tab) => tab.setAttribute('aria-pressed', String(tab.dataset.view === view)));
  byId('user-panel').hidden = view !== 'users';
  byId('billing-panel').hidden = view === 'users';
  byId('billing-items').replaceChildren();
  byId('billing-results').hidden = byId('billing-pages').hidden = true;
  byId('billing-status').textContent = '';
  byId('grant-subscription').hidden = view !== 'subscriptions';
  closeRevoke();
  const config = billingViews[view];
  if (!config) return;
  byId('billing-title').textContent = config.title;
  byId('billing-note').textContent = config.note;
  byId('billing-filter').hidden = !config.states.length;
  byId('billing-state').replaceChildren(new Option('همه', ''), ...config.states.map((state) => new Option(billingLabels[state], state)));
  byId('billing-columns').replaceChildren(...config.columns.map((name) => {
    const th = document.createElement('th'); th.scope = 'col'; th.textContent = name; return th;
  }));
  void loadBilling([null]);
}

function billingDate(value) {
  const date = new Date(typeof value === 'number' ? value * 1000 : value);
  return value && !Number.isNaN(date.getTime()) ? dates.format(date) : '—';
}

function billingRow(item, view) {
  const row = document.createElement('tr');
  const user = `${item.display_name || '—'} (${numbers.format(item.user_id)})`;
  let values;
  if (view === 'payments') {
    values = [numbers.format(item.id), user, numbers.format(item.amount_rials), billingLabels[item.status],
      item.source === 'manual' ? 'واریز دستی' : 'درگاه', item.manual_reference || item.gateway_reference || '—',
      item.subscription_id ? numbers.format(item.subscription_id) : '—', billingDate(item.created_at), billingDate(item.verified_at)];
  } else if (view === 'subscriptions') {
    values = [numbers.format(item.id), user, 'ViPS', billingLabels[item.status], billingDate(item.started_at),
      billingDate(item.ends_at), item.payment_id ? `پرداخت ${numbers.format(item.payment_id)}` : 'ثبت دستی'];
  } else {
    values = [numbers.format(item.subscription_id), item.actor, billingLabels[item.action], item.reason, billingDate(item.occurred_at)];
  }
  values.forEach((value) => { row.insertCell().textContent = value; });
  if (view === 'subscriptions') {
    const cell = row.insertCell();
    if (item.status === 'active') {
      const button = document.createElement('button');
      button.type = 'button'; button.className = 'secondary'; button.textContent = 'لغو';
      button.addEventListener('click', () => {
        if (billingWrite) return;
        closeRevoke();
        revokeId = item.id;
        byId('revoke-title').textContent = `لغو اشتراک ${numbers.format(item.id)} برای ${user}`;
        byId('revoke-subscription').hidden = false;
        byId('revoke-reason').focus();
      });
      cell.append(button);
    } else cell.textContent = '—';
  }
  return row;
}

function adminFetch(path, controller, body) {
  const headers = { Authorization: authorization };
  if (body) Object.assign(headers, { 'Content-Type': 'application/json', 'X-Admin-Action': '1' });
  return fetch(path, { headers, credentials: 'omit', cache: 'no-store', redirect: 'error', signal: controller.signal,
    method: body ? 'POST' : 'GET', body: body ? JSON.stringify(body) : undefined });
}

async function loadBilling(pages, message = '') {
  if (!authorization || !billingViews[billingView]) return;
  billingRequest?.abort();
  const controller = new AbortController();
  billingRequest = controller;
  const view = billingView;
  const status = byId('billing-status');
  status.textContent = 'در حال دریافت اطلاعات…';
  const url = new URL(`/api/admin/billing/${view}`, location.origin);
  const state = byId('billing-state').value;
  if (state) url.searchParams.set('state', state);
  if (pages.at(-1) !== null) url.searchParams.set('before', pages.at(-1));
  byId('billing-prev').disabled = byId('billing-next').disabled = true;
  try {
    const response = await adminFetch(url, controller);
    if (controller.signal.aborted) return;
    if ([401, 429, 503].includes(response.status)) { reset('دسترسی مدیریت برقرار نیست. دوباره وارد شو.'); return; }
    if (!response.ok) throw new Error('Request failed');
    const result = await response.json();
    if (controller.signal.aborted) return;
    billingCursors = pages;
    billingNext = result.next_before;
    byId('billing-items').replaceChildren(...result.items.map((item) => billingRow(item, view)));
    byId('billing-results').hidden = !result.items.length;
    byId('billing-pages').hidden = pages.length === 1 && billingNext === null;
    byId('billing-page').textContent = `صفحهٔ ${numbers.format(pages.length)}`;
    status.textContent = [message, result.items.length ? '' : 'موردی برای نمایش نیست.'].filter(Boolean).join(' ');
  } catch {
    if (!controller.signal.aborted) status.textContent = [message, 'دریافت فهرست ممکن نشد.'].filter(Boolean).join(' ');
  } finally {
    if (billingRequest === controller) {
      billingRequest = undefined;
      byId('billing-prev').disabled = billingCursors.length === 1;
      byId('billing-next').disabled = billingNext === null;
    }
  }
}

async function changeSubscription(path, body, button, message) {
  if (billingWrite || !authorization) return;
  const controller = new AbortController();
  billingWrite = controller;
  button.disabled = true;
  byId('billing-status').textContent = 'در حال ثبت تغییر…';
  try {
    const response = await adminFetch(path, controller, body);
    if (controller.signal.aborted) return;
    if ([401, 429, 503].includes(response.status)) { reset('دسترسی مدیریت برقرار نیست. دوباره وارد شو.'); return; }
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      if (!controller.signal.aborted) byId('billing-status').textContent = typeof data.detail === 'string' ? data.detail : 'ثبت تغییر ممکن نشد.';
      return;
    }
    if (controller.signal.aborted) return;
    closeRevoke();
    resetGrant();
    if (billingView !== 'users') void loadBilling([null], message);
  } catch {
    if (!controller.signal.aborted) byId('billing-status').textContent = 'ارتباط قطع شد. قبل از تلاش دوباره، وضعیت اشتراک را بررسی کن.';
  } finally {
    if (billingWrite === controller) billingWrite = undefined;
    button.disabled = false;
  }
}

billingTabs.forEach((tab) => tab.addEventListener('click', () => selectBilling(tab.dataset.view)));
byId('billing-state').addEventListener('change', () => { closeRevoke(); void loadBilling([null]); });
byId('billing-prev').addEventListener('click', () => { closeRevoke(); void loadBilling(billingCursors.slice(0, -1)); });
byId('billing-next').addEventListener('click', () => { if (billingNext !== null) { closeRevoke(); void loadBilling([...billingCursors, billingNext]); } });
byId('revoke-cancel').addEventListener('click', closeRevoke);
byId('grant-paid').addEventListener('change', syncGrantPayment);
syncGrantPayment();
byId('grant-subscription').addEventListener('submit', (event) => {
  event.preventDefault();
  const body = {
    user_id: byId('grant-user').valueAsNumber, days: byId('grant-days').valueAsNumber, reason: byId('grant-reason').value,
  };
  if (byId('grant-paid').checked) {
    body.manual_payment = { amount_rials: byId('grant-amount').valueAsNumber, reference: byId('grant-reference').value };
  }
  void changeSubscription('/api/admin/billing/subscriptions', body, byId('grant-submit'),
    body.manual_payment ? 'واریز دستی و اشتراک ViPS ثبت شدند.' : 'اشتراک دستی ثبت شد.');
});
byId('revoke-subscription').addEventListener('submit', (event) => {
  event.preventDefault();
  if (revokeId !== null) void changeSubscription(`/api/admin/billing/subscriptions/${revokeId}/revoke`,
    { reason: byId('revoke-reason').value }, byId('revoke-submit'), 'اشتراک لغو شد.');
});
