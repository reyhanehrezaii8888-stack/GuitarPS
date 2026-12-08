/* ============================================================
   GuitarPS — shared front-end script
   همهٔ صفحات از این فایل استفاده می‌کنند؛ هر بخش با بررسی وجود
   المان کار می‌کند تا در صفحه‌هایی که فرم نیست خطا ندهد.
   ============================================================ */

const TOKEN_KEY = 'guitarps_access_token';
const ANALYSIS_TRANSFER_KEY = 'guitarps_analysis_draft'; // فقط برای انتقال یک‌باره بین دو صفحه

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

/* ---------- منوی موبایل ---------- */
function closeMenu() {
  const links = $('.links');
  if (links) links.classList.remove('open');
}

/* ---------- حساب کاربری ---------- */
function syncAccountNav() {
  let signedIn = false;
  try {
    signedIn = Boolean(localStorage.getItem(TOKEN_KEY));
  } catch {
    // در مرورگرهایی که ذخیره‌سازی را مسدود کرده‌اند، گزینهٔ ورود نمایش داده شود.
  }
  document.documentElement.toggleAttribute('data-gps-signed-in', signedIn);
}

function initAccount() {
  const panel = $('#account-panel');
  if (!panel) return;

  const status = $('#account-status');
  const content = $('#account-content');
  const login = $('#account-login');
  const retry = $('#account-retry');
  const list = $('#account-challenges');
  const empty = $('#account-challenges-empty');
  let latestLoad = 0;

  const load = async () => {
    const requestId = ++latestLoad;
    content.hidden = login.hidden = retry.hidden = true;
    list?.replaceChildren();
    status.textContent = 'در حال بررسی حساب…';
    try {
      const token = localStorage.getItem(TOKEN_KEY);
      if (!token) {
        status.textContent = 'برای مشاهدهٔ حساب، ابتدا وارد شو.';
        login.hidden = false;
        return;
      }
      const response = await fetch('/api/auth/me', {
        headers: { Authorization: `Bearer ${token}` },
        cache: 'no-store',
      });
      if (requestId !== latestLoad) return;
      if (response.status === 401) {
        localStorage.removeItem(TOKEN_KEY);
        syncAccountNav();
        status.textContent = 'ورودت منقضی شده یا حساب در دسترس نیست. دوباره وارد شو.';
        login.hidden = false;
        return;
      }
      if (!response.ok) throw new Error('Account unavailable');
      const data = await response.json();
      if (requestId !== latestLoad) return;
      if (!Number.isInteger(data.remaining_analyses) || !Array.isArray(data.recent_challenges)
          || !data.recent_challenges.every(text => typeof text === 'string')) {
        throw new Error('Invalid account data');
      }
      if (list && empty) {
        for (const text of data.recent_challenges) {
          const item = document.createElement('li');
          item.textContent = text;
          list.append(item);
        }
        list.hidden = data.recent_challenges.length === 0;
        empty.hidden = !list.hidden;
      }
      $('#account-quota').textContent = data.remaining_analyses.toLocaleString('fa-IR');
      status.textContent = 'خوش اومدی! وارد حساب GuitarPS شدی.';
      content.hidden = false;
    } catch {
      if (requestId !== latestLoad) return;
      status.textContent = 'اطلاعات حساب در دسترس نیست. دوباره تلاش کن.';
      retry.hidden = false;
    }
  };

  retry.addEventListener('click', load);
  $('#account-logout').addEventListener('click', () => {
    latestLoad += 1;
    localStorage.removeItem(TOKEN_KEY);
    syncAccountNav();
    content.hidden = true;
    list?.replaceChildren();
    window.location.replace('/');
  });
  window.addEventListener('pageshow', (event) => { if (event.persisted) load(); });
  window.addEventListener('storage', (event) => {
    if (event.key === TOKEN_KEY || event.key === null) load();
  });
  load();
}

/* ---------- مودال ورود / ثبت‌نام ---------- */
function openAuth() {
  const modal = $('#auth-modal');
  if (!modal) return;
  modal.classList.add('show');
  document.body.style.overflow = 'hidden';
  const phone = $('#phone');
  if (phone) setTimeout(() => phone.focus(), 80);
}

function closeAuth() {
  const modal = $('#auth-modal');
  if (!modal) return;
  modal.classList.remove('show');
  document.body.style.overflow = '';
}

/* ---------- توست ---------- */
let toastTimer = null;
function toast(msg) {
  const t = $('#toast');
  if (!t) return;
  t.textContent = msg;
  t.style.display = 'block';
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.style.display = 'none'), 3600);
}

/* ---------- راه‌اندازی عمومی ---------- */
document.addEventListener('DOMContentLoaded', () => {
  /* چیپ‌های نمونه سؤال */
  $$('.chip').forEach((btn) => {
    btn.addEventListener('click', () => {
      const ta = $('#challenge');
      if (!ta) return;
      ta.value = btn.textContent.trim();
      ta.focus();
    });
  });

  /* آکاردئون سوالات متداول */
  $$('.faq-q').forEach((btn) => {
    btn.addEventListener('click', () => btn.parentElement.classList.toggle('open'));
  });

  /* بستن منو بعد از کلیک روی لینک */
  $$('.links a').forEach((a) => a.addEventListener('click', closeMenu));

  /* بستن مودال با کلیک بیرون و کلید Esc */
  const modal = $('#auth-modal');
  if (modal) {
    modal.addEventListener('click', (e) => {
      if (e.target.id === 'auth-modal') closeAuth();
    });
  }
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeAuth();
  });

  initAnalyze();
  initOtp();
  syncAccountNav();
  window.addEventListener('pageshow', syncAccountNav);
  window.addEventListener('storage', (event) => {
    if (event.key === TOKEN_KEY || event.key === null) syncAccountNav();
  });
  initAccount();
  if (window.location.hash === '#login' && $('#auth-modal')) {
    window.history.replaceState(null, '', window.location.pathname + window.location.search);
    openAuth();
  }
  initContactForm();
  markActiveNav();
});

/* ---------- فرم تحلیل چالش ---------- */
function initAnalyze() {
  const btn = $('#analyze');
  const challenge = $('#challenge');
  const level = $('#level');
  const guitar = $('#guitar');
  if (!btn || !challenge || !level || !guitar) return;

  const path = window.location.pathname;

  if (path === '/' || path === '/index.html') {
    btn.addEventListener('click', () => {
      try {
        sessionStorage.setItem(ANALYSIS_TRANSFER_KEY, JSON.stringify({
          challenge: challenge.value,
          level: level.value,
          guitar: guitar.value,
        }));
      } catch {
        // اگر ذخیرهٔ موقت ممکن نبود، باز هم به صفحهٔ تحلیل برو.
      }
      window.location.assign('/analysis.html');
    });
    return;
  }

  if (path !== '/analysis.html') return;

  try {
    const raw = sessionStorage.getItem(ANALYSIS_TRANSFER_KEY);
    sessionStorage.removeItem(ANALYSIS_TRANSFER_KEY);

    if (raw) {
      const fields = JSON.parse(raw);
      if (typeof fields?.challenge === 'string') {
        challenge.value = fields.challenge;
      }

      for (const [field, value] of [[level, fields?.level], [guitar, fields?.guitar]]) {
        if (Array.from(field.options).some(option => option.value === value)) {
          field.value = value;
        }
      }
    }
  } catch {
    // اگر انتقال موقت ممکن نبود، فرم همچنان قابل استفاده است.
  }

  const result = $('#form-result');
  const showResult = (message) => {
    if (!result) return;
    result.style.display = 'block';
    result.style.whiteSpace = 'pre-wrap';
    result.textContent = message;
  };

  btn.addEventListener('click', async () => {
    const text = challenge.value.trim();
    const maxLength = 2000;

    if (Array.from(text).length < 5 || Array.from(text).length > maxLength) {
      showResult(`متن چالش باید بین ۵ و ${maxLength.toLocaleString('fa-IR')} نویسه باشد.`);
      challenge.focus();
      return;
    }

    let token;
    try {
      token = localStorage.getItem(TOKEN_KEY);
    } catch {
      showResult('مرورگر اجازهٔ دسترسی به اطلاعات ورود را نمی‌دهد. تنظیمات مرورگر را بررسی کن.');
      return;
    }

    if (!token) {
      showResult('برای تحلیل، ابتدا وارد حساب شو و سپس دوباره دکمهٔ تحلیل را بزن.');
      openAuth();
      return;
    }

    btn.disabled = true;
    showResult('در حال تحلیل چالش…');

    try {
      const response = await fetch('/api/analyze', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({ problem: text, level: level.value, guitar: guitar.value }),
      });

      if (response.status === 401) {
        localStorage.removeItem(TOKEN_KEY);
        syncAccountNav();
        showResult('دوباره وارد حساب شو و بعد دکمهٔ تحلیل را بزن.');
        openAuth();
        return;
      }

      const data = await response.json().catch(() => ({}));

      if (!response.ok) {
        showResult(response.status < 500 && typeof data.detail === 'string'
          ? data.detail : 'تحلیل انجام نشد. لطفاً دوباره تلاش کن.');
        return;
      }

      showResult(typeof data.analysis === 'string' && data.analysis.trim()
        ? data.analysis : 'پاسخ تحلیل دریافت نشد.');

      const quota = $('#analysis .quota b');
      if (quota && Number.isInteger(data.remaining_analyses)) {
        quota.textContent = `${data.remaining_analyses.toLocaleString('fa-IR')} تحلیل رایگان`;
      }
    } catch {
      showResult('ارتباط با سرویس برقرار نشد. لطفاً دوباره تلاش کن.');
    } finally {
      btn.disabled = false;
    }
  });
}


/* ---------- جریان OTP ---------- */
function normalizeOtpDigits(value) {
  return value.trim().replace(/[۰-۹٠-٩]/g, digit => String(digit.charCodeAt(0) & 15));
}

function initOtp() {
  const requestBtn = $('#request-otp');
  const verifyBtn = $('#verify-otp');
  const backBtn = $('#back-phone');

  if (requestBtn) {
    requestBtn.addEventListener('click', async () => {
      const phone = normalizeOtpDigits($('#phone').value);
      const msg = $('#phone-msg');
      if (!/^09\d{9}$/.test(phone)) {
        msg.textContent = 'شماره موبایل معتبر وارد کن.';
        return;
      }
      msg.textContent = 'در حال ارسال کد…';
      try {
        const r = await fetch('/api/auth/otp/request', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ phone }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.detail || d.message || 'ارسال کد ناموفق بود.');
        $('#step-phone').classList.remove('active');
        $('#step-otp').classList.add('active');
        $('#auth-desc').textContent = 'کد تایید ارسال‌شده به ' + phone + ' را وارد کن.';
        $('#otp').focus();
      } catch (e) {
        msg.textContent =
          e.message === 'Failed to fetch'
            ? 'اتصال به سرویس احراز هویت برقرار نشد؛ مطمئن شو API در دسترس است.'
            : e.message;
      }
    });
  }

  if (verifyBtn) {
    verifyBtn.addEventListener('click', async () => {
      const phone = normalizeOtpDigits($('#phone').value);
      const otp = normalizeOtpDigits($('#otp').value);
      const msg = $('#otp-msg');
      if (!otp) {
        msg.textContent = 'کد پیامکی را وارد کن.';
        return;
      }
      msg.textContent = 'در حال بررسی کد…';
      try {
        const r = await fetch('/api/auth/otp/verify', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ phone, code: otp }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.detail || d.message || 'کد تایید معتبر نیست.');

        const token = d.access_token || d.token;
        if (!token) throw new Error('اطلاعات ورود دریافت نشد. دوباره تلاش کن.');
        localStorage.setItem(TOKEN_KEY, token);
        syncAccountNav();

        closeAuth();
        toast('ورود با موفقیت انجام شد.');
        const result = $('#form-result');
        const ta = $('#challenge');
        if (window.location.pathname === '/analysis.html' && result && ta && ta.value.trim()) {
          result.style.display = 'block';
          result.textContent = 'حساب تأیید شد. برای شروع، دکمهٔ تحلیل رایگان چالش را بزن.';
        }
      } catch (e) {
        msg.textContent =
          e.message === 'Failed to fetch'
            ? 'اتصال به سرویس تایید برقرار نشد؛ مطمئن شو API در دسترس است.'
            : e.message;
      }
    });
  }

  if (backBtn) {
    backBtn.addEventListener('click', () => {
      $('#step-otp').classList.remove('active');
      $('#step-phone').classList.add('active');
      $('#auth-desc').textContent = 'شماره موبایلت را وارد کن تا کد تایید برایت پیامک شود.';
    });
  }
}

/* ---------- فرم تماس (بدون بک‌اند: mailto) ---------- */
function initContactForm() {
  const form = $('#contact-form');
  if (!form) return;

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const name = $('#c-name').value.trim();
    const email = $('#c-email').value.trim();
    const subject = $('#c-subject').value.trim();
    const body = $('#c-body').value.trim();
    const note = $('#contact-note');

    if (!name || !body) {
      note.textContent = 'نام و متن پیام را کامل کن.';
      note.style.color = '#ba3152';
      return;
    }

    const mail =
      'mailto:hello@guitarreyhane.ir' +
      '?subject=' + encodeURIComponent((subject || 'پیام از سایت GuitarPS') + ' — ' + name) +
      '&body=' + encodeURIComponent(body + '\n\n' + name + (email ? ' | ' + email : ''));

    window.location.href = mail;
    note.textContent = 'در حال باز کردن برنامهٔ ایمیل… اگر باز نشد، مستقیم به hello@guitarreyhane.ir بنویس.';
    note.style.color = '#208768';
  });
}

/* ---------- فعال‌کردن لینک صفحهٔ جاری در منو ---------- */
function markActiveNav() {
  const here = location.pathname.split('/').pop() || 'index.html';
  $$('.links a').forEach((a) => {
    const href = a.getAttribute('href') || '';
    if (href === here) a.style.color = 'var(--p)';
  });
}
