'use strict';

const byId = (id) => document.getElementById(id);
const login = byId('login');
const password = byId('password');
const dashboard = byId('dashboard');
const statusText = byId('status');
const dates = new Intl.DateTimeFormat('fa-IR', { dateStyle: 'medium', timeZone: 'Asia/Tehran' });
const numbers = new Intl.NumberFormat('fa-IR');
let authorization = '';
let pending;
let cursors = [null];
let nextCursor = null;

function reset(message = '') {
  pending?.abort();
  pending = undefined;
  authorization = '';
  resetBilling();
  password.value = '';
  cursors = [null];
  nextCursor = null;
  dashboard.hidden = true;
  byId('users').replaceChildren();
  byId('total-users').textContent = '';
  byId('total-analyses').textContent = '';
  login.hidden = false;
  byId('sign-in').disabled = false;
  statusText.textContent = message;
}

function render(data) {
  byId('total-users').textContent = numbers.format(data.total_users);
  byId('total-analyses').textContent = numbers.format(data.total_analyses);
  byId('users').replaceChildren(...data.users.map((user) => {
    const row = document.createElement('tr');
    const date = new Date(user.created_at);
    for (const [index, value] of [numbers.format(user.id), user.display_name || '—', user.phone,
      numbers.format(user.used_analyses), Number.isNaN(date.getTime()) ? '—' : dates.format(date)].entries()) {
      const cell = row.insertCell();
      cell.textContent = value;
      if (index === 2) cell.dir = 'ltr';
    }
    return row;
  }));
  byId('results').hidden = !data.users.length;
  byId('empty').hidden = !!data.users.length;
  byId('pages').hidden = cursors.length === 1 && nextCursor === null;
  byId('page-number').textContent = `صفحهٔ ${numbers.format(cursors.length)}`;
}

function setBusy(busy) {
  byId('sign-in').disabled = busy;
  byId('previous').disabled = busy || cursors.length === 1;
  byId('next').disabled = busy || nextCursor === null;
}

async function load(pages) {
  if (pending || !authorization) return;
  const controller = new AbortController();
  pending = controller;
  setBusy(true);
  statusText.textContent = 'در حال دریافت اطلاعات…';
  try {
    const url = new URL('/api/admin/users', location.origin);
    if (pages.at(-1) !== null) url.searchParams.set('before', pages.at(-1));
    const response = await fetch(url, { headers: { Authorization: authorization }, credentials: 'omit',
      cache: 'no-store', redirect: 'error', signal: controller.signal });
    if (!response.ok) {
      const messages = {
        401: 'نام کاربری یا رمز مدیر درست نیست.',
        429: 'تعداد تلاش‌ها زیاد است. کمی صبر کن و دوباره امتحان کن.',
        503: 'دسترسی مدیریت هنوز روی سرور تنظیم نشده است.',
      };
      reset(messages[response.status] || 'دریافت اطلاعات ممکن نشد. دوباره وارد شو.');
      return;
    }
    const data = await response.json();
    if (controller.signal.aborted) return;
    cursors = pages;
    nextCursor = data.next_before;
    render(data);
    const firstLoad = dashboard.hidden;
    login.hidden = true;
    dashboard.hidden = false;
    statusText.textContent = '';
    if (firstLoad) byId('dashboard-title').focus();
  } catch {
    if (!controller.signal.aborted) reset('ارتباط با سرور برقرار نشد. دوباره وارد شو.');
  } finally {
    if (pending === controller) {
      pending = undefined;
      setBusy(false);
    }
  }
}

login.addEventListener('submit', (event) => {
  event.preventDefault();
  if (pending) return;
  const username = byId('username').value.trim();
  if (!/^[\x21-\x7e]+$/.test(username) || username.includes(':') || !/^[\x20-\x7e]+$/.test(password.value)) {
    statusText.textContent = 'برای نام کاربری و رمز مدیر از نویسه‌های انگلیسی استفاده کن.';
    return;
  }
  authorization = `Basic ${btoa(`${username}:${password.value}`)}`;
  password.value = '';
  void load([null]);
});
byId('next').addEventListener('click', () => { if (nextCursor !== null) void load([...cursors, nextCursor]); });
byId('previous').addEventListener('click', () => { if (cursors.length > 1) void load(cursors.slice(0, -1)); });
byId('logout').addEventListener('click', () => { reset(); byId('username').focus(); });
window.addEventListener('pagehide', () => reset());
