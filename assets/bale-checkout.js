(() => {
  const buy = document.getElementById('bale-buy');
  const check = document.getElementById('bale-check');
  const status = document.getElementById('bale-status');
  const link = document.getElementById('bale-link');
  const endpoint = '/api/billing/bale/orders';
  const storageKey = 'guitarps_bale_order';
  let orderId;
  try { orderId = sessionStorage.getItem(storageKey); } catch { /* optional storage */ }
  check.hidden = !/^\d+$/.test(orderId || '');

  async function request(path, method = 'GET') {
    const token = localStorage.getItem(TOKEN_KEY);
    if (!token) return signIn();
    const response = await fetch(path, {
      method, headers: { Authorization: `Bearer ${token}` }, cache: 'no-store',
      signal: AbortSignal.timeout(10000),
    });
    if (response.status === 401) return signIn();
    if (response.status === 503) {
      status.textContent = 'خرید با کیف پول بله فعلاً فعال نیست.';
      return;
    }
    if (response.status === 404 && method === 'GET') {
      status.textContent = 'این سفارش در حساب فعلی پیدا نشد.';
      link.hidden = true;
      check.hidden = true;
      return;
    }
    if (!response.ok) throw new Error('Checkout request failed');
    return response.json();
  }

  function signIn() {
    link.hidden = true;
    status.textContent = 'وارد حساب شو و دوباره همین دکمه را بزن.';
    openAuth();
  }

  async function run(action) {
    buy.disabled = check.disabled = true;
    status.textContent = 'در حال بررسی…';
    try { await action(); } catch {
      status.textContent = 'ارتباط برقرار نشد. دوباره تلاش کن.';
    } finally { buy.disabled = check.disabled = false; }
  }

  buy.addEventListener('click', () => run(async () => {
    link.hidden = true;
    const order = await request(endpoint, 'POST');
    if (!order) return;
    const url = new URL(order.bot_url);
    if (url.origin !== 'https://ble.ir' || url.username || url.password ||
        !/^\/[A-Za-z0-9_]{3,32}$/.test(url.pathname) ||
        !/^vips_[A-Za-z0-9_-]{32}$/.test(url.searchParams.get('start') || '') ||
        !Number.isSafeInteger(order.id) || order.id <= 0) throw new Error('Invalid order');
    orderId = order.id;
    try { sessionStorage.setItem(storageKey, String(orderId)); } catch { /* optional storage */ }
    link.href = url.href;
    link.hidden = check.hidden = false;
    status.textContent = 'لینک سفارش را در ربات باز کن و پس از پرداخت، وضعیت را اینجا بررسی کن. لینک را با دیگران به اشتراک نگذار.';
  }));

  check.addEventListener('click', () => run(async () => {
    const order = await request(`${endpoint}/${encodeURIComponent(orderId)}`);
    if (!order) return;
    const messages = {
      verified: 'پرداخت تأیید شد. وضعیت ViPS را در صفحهٔ حساب ببین.',
      expired: 'مهلت این سفارش تمام شده؛ برای خرید، سفارش تازه بساز.',
      failed: 'پرداخت موفق نبود؛ برای خرید دوباره تلاش کن.',
      refunded: 'مبلغ این سفارش بازگردانده شده است.',
      pending: 'پرداخت هنوز تأیید نشده. اگر پرداخت کرده‌ای، دوباره پرداخت نکن؛ کمی بعد وضعیت را بررسی کن.',
    };
    if (order.status !== 'pending') link.hidden = true;
    status.textContent = messages[order.status] || 'وضعیت سفارش نامشخص است.';
  }));
})();
