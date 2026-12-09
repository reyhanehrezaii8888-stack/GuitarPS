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
      const name = typeof data.name === 'string' ? data.name : '';
      const quotaLabel = $('#account-quota-label');
      quotaLabel.textContent = data.vips_active ? 'اشتراک فعال ViPS' : 'تحلیل رایگان باقی‌مانده';
      $('#account-quota').textContent = data.vips_active ? 'تحلیل نامحدود' : data.remaining_analyses.toLocaleString('fa-IR');
      status.textContent = name ? `${name}، خوش اومدی!` : 'خوش اومدی! وارد حساب GuitarPS شدی.';
      content.hidden = false;
    } catch {
      if (requestId !== latestLoad) return;
      status.textContent = 'اطلاعات حساب در دسترس نیست. دوباره تلاش کن.';
      retry.hidden = false;
    }
  };

  retry.addEventListener('click', load);
  login.addEventListener('click', (event) => {
    event.preventDefault();
    openAuth();
  });
  window.addEventListener('guitarps:sign-in', load);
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
let authDialog;
function openAuth(mode = 'login') {
  closeMenu();
  authDialog ??= createAuthDialog();
  authDialog.open(mode);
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

  initAnalyze();
  syncAccountNav();
  window.addEventListener('pageshow', syncAccountNav);
  window.addEventListener('storage', (event) => {
    if (event.key === TOKEN_KEY || event.key === null) syncAccountNav();
  });
  initAccount();
  const authHash = window.location.hash;
  if (authHash === '#login' || authHash === '#sms') {
    window.history.replaceState(null, '', window.location.pathname + window.location.search);
    openAuth(authHash === '#sms' ? 'register' : 'login');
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

  const saveDraft = () => {
    try {
      sessionStorage.setItem(ANALYSIS_TRANSFER_KEY, JSON.stringify({
        challenge: challenge.value,
        level: level.value,
        guitar: guitar.value,
      }));
    } catch {
      // خطای ذخیرهٔ موقت نباید جلوی ورود یا جابه‌جایی بین صفحات را بگیرد.
    }
  };

  if (path === '/' || path === '/index.html') {
    btn.addEventListener('click', () => {
      saveDraft();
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

  const quota = $('#analysis .quota b');
  let quotaRequest = 0;
  const showQuota = (data) => {
    if (quota && Number.isInteger(data.remaining_analyses)) {
      quota.textContent = data.vips_active ? 'تحلیل نامحدود با ViPS' : `${data.remaining_analyses.toLocaleString('fa-IR')} تحلیل رایگان`;
    }
  };
  const refreshQuota = async () => {
    if (!quota) return;
    const request = ++quotaRequest;
    quota.textContent = '—';
    try {
      const token = localStorage.getItem(TOKEN_KEY);
      if (!token) return;
      const response = await fetch('/api/auth/me', { headers: { Authorization: `Bearer ${token}` }, cache: 'no-store' });
      if (!response.ok) return;
      const data = await response.json();
      if (request === quotaRequest && token === localStorage.getItem(TOKEN_KEY)) showQuota(data);
    } catch {
      // Quota display is optional; the server always enforces access.
    }
  };
  window.addEventListener('guitarps:sign-in', refreshQuota);
  window.addEventListener('pageshow', (event) => { if (event.persisted) refreshQuota(); });
  void refreshQuota();

  btn.addEventListener('click', async () => {
    if (btn.disabled) return;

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
    quotaRequest += 1;
    showResult('در حال تحلیل چالش…');
    const closeWaiting = showAnalysisWaitingScreen();
    let needsLogin = false;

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
        needsLogin = true;
        if (quota) quota.textContent = '—';
        return;
      }

      const data = await response.json().catch(() => ({}));

      if (!response.ok) {
        if (response.status === 403) void refreshQuota();
        showResult(response.status < 500 && typeof data.detail === 'string'
          ? data.detail : 'تحلیل انجام نشد. لطفاً دوباره تلاش کن.');
        return;
      }

      showResult(typeof data.analysis === 'string' && data.analysis.trim()
        ? data.analysis : 'پاسخ تحلیل دریافت نشد.');

      quotaRequest += 1;
      showQuota(data);
    } catch {
      showResult('ارتباط با سرویس برقرار نشد. لطفاً دوباره تلاش کن.');
    } finally {
      btn.disabled = false;
      closeWaiting();

      if (needsLogin) {
        openAuth();
      } else if (result) {
        result.setAttribute('tabindex', '-1');
        result.style.scrollMarginTop = '88px';
        result.focus({ preventScroll: true });
        result.scrollIntoView({ block: 'start', behavior: 'instant' });
      }
    }
  });
}

/* ---------- صفحهٔ انتظار تحلیل ---------- */
function showAnalysisWaitingScreen() {
  const waiting = document.createElement('dialog');
  if (typeof waiting.showModal !== 'function') return () => {};

  waiting.id = 'gps-analysis-wait';
  waiting.setAttribute('aria-labelledby', 'gps-wait-title');
  waiting.setAttribute('aria-describedby', 'gps-wait-summary');

  const css = document.createElement('style');
  css.textContent = `
    #gps-analysis-wait {
      --wait-bg:#fbf8fc;--wait-paper:#fff;--wait-ink:#25172d;--wait-muted:#66596e;
      --wait-line:#ebdfef;--wait-violet:#79009f;--wait-tint:#f6ebfb;--wait-glow:#ead3f6;
      --wait-dot:#b488c0;--wait-shadow:#36104313;--wait-brand:#9100be;
      position:fixed;inset:0;margin:0;padding:0;border:0;max-width:none;max-height:none;
      width:100%;height:100%;overflow:auto;overscroll-behavior:contain;
      background:radial-gradient(ellipse at 50% 35%,var(--wait-glow),transparent 60%),var(--wait-bg);
      color:var(--wait-ink);font:inherit;line-height:1.85;
    }
    #gps-analysis-wait[open]{display:flex;flex-direction:column}
    #gps-analysis-wait, #gps-analysis-wait *{box-sizing:border-box}
    #gps-analysis-wait::backdrop{background:#24102d66}
    #gps-analysis-wait .wait-top{background:var(--wait-paper);border-bottom:1px solid var(--wait-line);padding:15px 16px}
    #gps-analysis-wait .wait-brand{width:min(1050px,100%);margin:auto;display:flex;align-items:center;gap:10px;font-size:1.15rem;font-weight:900}
    #gps-analysis-wait .wait-mark{width:37px;height:37px;border-radius:11px;display:grid;place-items:center;color:#fff;background:linear-gradient(145deg,#a222cb,#79009f);box-shadow:0 5px 16px #9100be38}
    #gps-analysis-wait .wait-center{flex:1;display:grid;place-items:center;padding:22px 16px}
    #gps-analysis-wait .wait-card{width:min(100%,600px);position:relative;isolation:isolate;overflow:hidden;text-align:center;background:var(--wait-paper);border:1px solid var(--wait-line);border-radius:23px;padding:clamp(24px,6vw,47px) clamp(17px,6vw,48px);box-shadow:0 20px 65px var(--wait-shadow)}
    #gps-analysis-wait .wait-card::before{content:'';position:absolute;inset:0 0 auto;height:215px;background:radial-gradient(circle,var(--wait-dot) 1px,transparent 1.2px) 50% 50%/15px 15px;opacity:.26;mask-image:radial-gradient(ellipse 49% 75% at 50% 5%,black,transparent 94%);z-index:-1}
    #gps-analysis-wait .wait-card::after{content:'';position:absolute;inset:0 0 auto;height:2px;background:linear-gradient(90deg,transparent,var(--wait-brand),transparent);opacity:.55}
    #gps-analysis-wait .wait-figure{position:relative;width:min(100%,246px);height:142px;margin:0 auto 17px;display:grid;place-items:center;color:var(--wait-brand)}
    #gps-analysis-wait .wait-figure::before{content:'';position:absolute;width:132px;height:132px;border-radius:50%;background:radial-gradient(circle,var(--wait-tint) 60%,transparent 70%);box-shadow:0 0 48px var(--wait-tint)}
    #gps-analysis-wait .wait-figure svg{position:relative;display:block;width:100%;height:auto}
    #gps-analysis-wait .wait-strings path{transform-box:fill-box;transform-origin:center;animation:gps-wait-pluck 1.7s ease-in-out infinite}
    #gps-analysis-wait .wait-strings path:nth-child(2){animation-delay:-.25s}
    #gps-analysis-wait .wait-strings path:nth-child(3){animation-delay:-.47s}
    #gps-analysis-wait .wait-strings path:nth-child(4){animation-delay:-.67s}
    #gps-analysis-wait .wait-strings path:nth-child(5){animation-delay:-.92s}
    #gps-analysis-wait .wait-strings path:nth-child(6){animation-delay:-1.14s}
    @keyframes gps-wait-pluck{0%,100%{transform:scaleY(.14)}32%{transform:scaleY(1)}60%{transform:scaleY(-.67)}80%{transform:scaleY(.62)}}
    #gps-analysis-wait .wait-kicker{display:inline-block;color:var(--wait-violet);background:var(--wait-tint);border-radius:999px;padding:3px 12px;font-size:.76rem;font-weight:700}
    #gps-wait-title{font-size:clamp(1.33rem,5vw,2rem);line-height:1.5;font-weight:900;margin:12px 0 7px;letter-spacing:-.022em;outline:none}
    #gps-wait-summary{color:var(--wait-muted);max-width:35ch;margin:0 auto;font-size:clamp(.88rem,2.6vw,1rem)}
    #gps-analysis-wait .wait-dots{display:flex;justify-content:center;gap:7px;margin:22px auto 14px;color:var(--wait-brand)}
    #gps-analysis-wait .wait-dots span{width:6px;height:6px;background:currentColor;border-radius:50%;animation:gps-wait-beat 1.5s ease-in-out infinite}
    #gps-analysis-wait .wait-dots span:nth-child(2){animation-delay:.16s}
    #gps-analysis-wait .wait-dots span:nth-child(3){animation-delay:.32s}
    @keyframes gps-wait-beat{0%,80%,100%{opacity:.35}40%{opacity:1;transform:translateY(-4px)}}
    #gps-analysis-wait .wait-tip{font-size:.78rem;color:var(--wait-muted);margin:0}
    @media(prefers-color-scheme:dark){#gps-analysis-wait{--wait-bg:#180f1e;--wait-paper:#221529;--wait-ink:#fff1ff;--wait-muted:#c5b0cc;--wait-line:#40284b;--wait-violet:#eca6ff;--wait-tint:#321c3d;--wait-glow:#502659;--wait-dot:#82578c;--wait-shadow:#0005;--wait-brand:#c051e0}}
    @media(prefers-reduced-motion:reduce){#gps-analysis-wait *{animation:none!important}}
  `;

  const cleanup = () => {
    if (waiting.open) waiting.close();
    waiting.remove();
    css.remove();
  };

  try {
    waiting.innerHTML = `
    <div class="wait-top">
      <div class="wait-brand">
        <span class="wait-mark" aria-hidden="true">
          <svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
            <path d="M12 3c4 0 8 1.7 8 5.3 0 3.9-4.9 10.7-7.1 12.4a1.4 1.4 0 0 1-1.8 0C8.9 19 4 12.2 4 8.3 4 4.7 8 3 12 3Z"/>
            <path d="M8.5 8.5h7m-5.5 3h4"/>
          </svg>
        </span>
        <bdi>GuitarPS</bdi>
      </div>
    </div>
    <div class="wait-center">
      <div class="wait-card">
        <div class="wait-figure" aria-hidden="true">
          <svg viewBox="0 0 260 148" fill="none">
            <circle cx="130" cy="74" r="60" fill="var(--wait-tint)" stroke="currentColor" stroke-opacity=".27"/>
            <circle cx="130" cy="74" r="49" stroke="currentColor" stroke-opacity=".19" stroke-dasharray="2 5"/>
            <circle cx="130" cy="74" r="39" stroke="currentColor" stroke-opacity=".11"/>
            <path d="M15 48h230M15 58h230M15 68h230M15 78h230M15 88h230M15 98h230" stroke="currentColor" stroke-opacity=".18"/>
            <g class="wait-strings" stroke="currentColor" stroke-linecap="round">
              <path d="M15 48h47c30 0 42-12 68-12s38 12 68 12h47" stroke-width="1.15" opacity=".6"/>
              <path d="M15 58h47c30 0 42-17 68-17s38 17 68 17h47" stroke-width="1.25" opacity=".7"/>
              <path d="M15 68h47c30 0 42-20 68-20s38 20 68 20h47" stroke-width="1.4" opacity=".82"/>
              <path d="M15 78h47c30 0 42-19 68-19s38 19 68 19h47" stroke-width="1.55"/>
              <path d="M15 88h47c30 0 42-16 68-16s38 16 68 16h47" stroke-width="1.65" opacity=".83"/>
              <path d="M15 98h47c30 0 42-12 68-12s38 12 68 12h47" stroke-width="1.8" opacity=".7"/>
            </g>
            <path d="M199 24v12m-6-6h12M59 109v8m-4-4h8" stroke="currentColor" stroke-linecap="round" opacity=".7"/>
          </svg>
        </div>
        <span class="wait-kicker">تحلیل چالش نوازندگی</span>
        <h2 id="gps-wait-title" tabindex="-1" autofocus>هوش مصنوعی در حال تحلیل چالش توست…</h2>
        <p id="gps-wait-summary">داریم توضیح چالشت رو بررسی می‌کنیم تا یک تمرین متناسب با سطح نوازندگیت پیشنهاد بدیم.</p>
        <div class="wait-dots" aria-hidden="true"><span></span><span></span><span></span></div>
        <p class="wait-tip">به‌محض آماده‌شدن، نتیجه همین‌جا نمایش داده می‌شه.</p>
      </div>
    </div>`;

    document.head.append(css);
    document.body.append(waiting);
    waiting.showModal();
  } catch {
    cleanup();
    return () => {};
  }

  return cleanup;
}


/* ---------- ورود با رمز، ثبت‌نام و بازیابی با پیامک ---------- */
function normalizeOtpDigits(value) {
  return value.trim().replace(/[۰-۹٠-٩]/g, digit => String(digit.charCodeAt(0) & 15));
}

async function postAuth(path, payload) {
  let response;
  try {
    response = await fetch(`/api/auth/${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      cache: 'no-store',
      signal: typeof AbortSignal.timeout === 'function' ? AbortSignal.timeout(20000) : undefined,
      body: JSON.stringify(payload),
    });
  } catch {
    throw new Error('ارتباط با سرویس ورود برقرار نشد. دوباره تلاش کن.');
  }
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    const message = typeof data?.detail === 'string' ? data.detail : 'درخواست انجام نشد. دوباره تلاش کن.';
    throw Object.assign(new Error(message), { status: response.status });
  }
  return data;
}

function completeSignIn(data) {
  if (typeof data.access_token !== 'string' || !data.access_token) {
    throw new Error('اطلاعات ورود دریافت نشد. دوباره تلاش کن.');
  }
  try {
    localStorage.setItem(TOKEN_KEY, data.access_token);
  } catch {
    throw new Error('مرورگر اجازهٔ ذخیرهٔ ورود را نمی‌دهد. تنظیمات مرورگر را بررسی کن و دوباره وارد شو.');
  }
  syncAccountNav();
  window.dispatchEvent(new Event('guitarps:sign-in'));
  toast('وارد حساب شدی.');
  const result = $('#form-result');
  if (window.location.pathname === '/analysis.html' && result && $('#challenge')?.value.trim()) {
    result.style.display = 'block';
    result.textContent = 'وارد شدی. برای شروع، دکمهٔ «تحلیل رایگان چالش» را بزن.';
  }
}

function createAuthDialog() {
  const dialog = document.createElement('dialog');
  dialog.id = 'auth-modal';
  dialog.className = 'auth-dialog';
  dialog.setAttribute('aria-labelledby', 'auth-title');
  dialog.setAttribute('aria-describedby', 'auth-desc');
  dialog.innerHTML = `
    <button class="auth-close" type="button" aria-label="بستن">×</button>
    <h2 id="auth-title"></h2>
    <p id="auth-desc"></p>
    <form class="auth-form" method="post" novalidate>
      <div data-auth-field="phone">
        <label for="auth-phone">شماره موبایل</label>
        <input id="auth-phone" name="username" type="tel" inputmode="tel" autocomplete="username" placeholder="09xxxxxxxxx" maxlength="15" dir="ltr">
      </div>
      <div data-auth-field="code">
        <label for="auth-code">کد پیامکی</label>
        <input id="auth-code" type="text" inputmode="numeric" autocomplete="one-time-code" maxlength="5" dir="ltr">
      </div>
      <div data-auth-field="name">
        <label for="auth-name">نام</label>
        <input id="auth-name" name="name" type="text" autocomplete="name" maxlength="80">
      </div>
      <div data-auth-field="password">
        <label for="auth-password">رمز عبور</label>
        <input id="auth-password" name="password" type="password" maxlength="128" dir="ltr">
        <small id="auth-password-hint" hidden>رمز باید دست‌کم ۸ نویسه داشته باشد.</small>

      </div>
      <div data-auth-field="confirm">
        <label for="auth-confirm">تکرار رمز عبور</label>
        <input id="auth-confirm" type="password" autocomplete="new-password" maxlength="128" dir="ltr">
      </div>
      <p class="auth-msg" role="status"></p>
      <button class="primary" type="submit"></button>
      <div class="auth-actions">
        <button type="button" data-auth-action="register">ساخت حساب</button>
        <button type="button" data-auth-action="reset">رمزم را فراموش کردم</button>
        <button type="button" data-auth-action="login">برگشت به ورود</button>
        <button type="button" data-auth-action="edit">تغییر شماره یا گرفتن کد تازه</button>
      </div>
    </form>`;

  const form = $('form', dialog);
  const title = $('#auth-title', dialog);
  const desc = $('#auth-desc', dialog);
  const msg = $('.auth-msg', dialog);
  const submit = $('[type=submit]', dialog);
  const fields = Object.fromEntries($$('[data-auth-field]', dialog).map((row) => [row.dataset.authField, $('input', row)]));
  const actions = $$('[data-auth-action]', dialog);
  let mode = 'login';
  let step = 'login';
  let sentPhone = '';
  let needsName = false;
  let busy = false;
  let revision = 0;

  function setBusy(value) {
    busy = value;
    submit.disabled = value;
    for (const action of actions) action.disabled = value;
  }

  function show(next, notice = '') {
    revision += 1;
    step = next;
    setBusy(false);
    const reset = mode === 'reset';
    const profile = step === 'profile';
    const formFields = {
      login: ['phone', 'password'],
      request: ['phone'],
      code: ['code'],
      profile: needsName ? ['phone', 'name', 'password', 'confirm'] : ['phone', 'password', 'confirm'],
    }[step];
    for (const [name, input] of Object.entries(fields)) {
      const visible = formFields.includes(name);
      input.parentElement.hidden = !visible;
      input.disabled = !visible;
      if (name !== 'phone') input.value = '';
    }
    fields.phone.readOnly = profile;
    if (profile) fields.phone.value = sentPhone;
    fields.password.autocomplete = profile ? 'new-password' : 'current-password';
    fields.password.setAttribute('aria-describedby', profile ? 'auth-password-hint' : '');
    $('#auth-password-hint', dialog).hidden = !profile;

    [title.textContent, desc.textContent, submit.textContent] = {
      login: ['ورود به GuitarPS', 'با شماره موبایل و رمز عبورت وارد شو.', 'ورود'],
      request: [reset ? 'بازیابی رمز عبور' : 'ساخت حساب GuitarPS', 'شماره موبایلت را وارد کن تا کد تأیید برایت پیامک شود.', 'دریافت کد تأیید'],
      code: ['تأیید شماره موبایل', `کد پنج‌رقمی ارسال‌شده به ${sentPhone} را وارد کن.`, 'تأیید کد'],
      profile: [needsName ? 'تکمیل ثبت‌نام' : 'تعیین رمز عبور جدید',
        needsName ? 'شماره‌ات تأیید شد. برای تکمیل حساب، نام و رمزت را وارد کن.' : 'شماره‌ات تأیید شد. یک رمز تازه برای حسابت انتخاب کن.',
        needsName ? 'ساخت حساب و ورود' : 'ذخیرهٔ رمز و ورود'],
    }[step];

    for (const action of actions) {
      action.hidden = !({ login: ['register', 'reset'], request: ['login'], code: ['edit', 'login'], profile: ['login'] }[step])
        .includes(action.dataset.authAction);
    }
    msg.textContent = notice;
    if (!dialog.open) dialog.showModal();
    fields[profile ? (needsName ? 'name' : 'password') : formFields[0]].focus();
  }

  function open(nextMode = 'login', notice = '') {
    mode = nextMode;
    sentPhone = '';
    show(mode === 'login' ? 'login' : 'request', notice);
  }

  function close() {
    revision += 1;
    form.reset();
    sentPhone = '';
    msg.textContent = '';
    dialog.close();
  }

  $('.auth-close', dialog).addEventListener('click', close);
  dialog.addEventListener('cancel', (event) => { event.preventDefault(); close(); });
  for (const action of actions) {
    action.addEventListener('click', () => open(action.dataset.authAction === 'edit' ? mode : action.dataset.authAction));
  }

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (busy) return;
    const phone = normalizeOtpDigits(fields.phone.value);
    const code = normalizeOtpDigits(fields.code.value);
    const password = fields.password.value;
    const name = fields.name.value.trim();
    const fail = (field, message) => {
      msg.textContent = message;
      fields[field].focus();
    };
    if (['login', 'request'].includes(step) && !/^09\d{9}$/.test(phone)) return fail('phone', 'شماره موبایل معتبر وارد کن.');
    if (step === 'login' && !password) return fail('password', 'رمز عبورت را وارد کن.');
    if (step === 'code' && !/^\d{5}$/.test(code)) return fail('code', 'کد پیامکی باید پنج رقم باشد.');
    if (step === 'profile') {
      if (needsName && !/\p{L}/u.test(name)) return fail('name', 'نامت را وارد کن.');
      if (Array.from(password).length < 8 || !password.trim()) return fail('password', 'رمزی با دست‌کم ۸ نویسه وارد کن که فقط فاصله نباشد.');
      if (password !== fields.confirm.value) return fail('confirm', 'رمز عبور و تکرارش یکسان نیستند.');
    }

    const version = revision;
    setBusy(true);
    msg.textContent = step === 'request' ? 'در حال ارسال کد…' : 'در حال بررسی…';
    try {
      if (step === 'request') {
        await postAuth('otp/request', { phone, purpose: mode });
        if (version !== revision) return;
        sentPhone = phone;
        fields.phone.value = phone;
        show('code');
      } else if (step === 'code') {
        const data = await postAuth('otp/verify', { phone: sentPhone, code, purpose: mode });
        if (version !== revision) return;
        if (data.status !== 'profile_required' || data.phone !== sentPhone || typeof data.needs_name !== 'boolean') {
          throw new Error('تأیید شماره کامل نشد. دوباره کد بگیر.');
        }
        needsName = data.needs_name;
        show('profile');
      } else {
        const data = step === 'login' ? await postAuth('password/login', { phone, password })
          : await postAuth('profile', { phone: sentPhone, name: needsName ? name : undefined, password });
        if (version !== revision) return;
        completeSignIn(data);
        close();
      }
    } catch (error) {
      if (version !== revision) return;
      if (step === 'profile' && error.status === 401) show('request', error.message);
      else if (step === 'code' && error.status === 409) open('login', error.message);
      else msg.textContent = error.message;
    } finally {
      if (version === revision) setBusy(false);
    }
  });
  document.body.append(dialog);
  return { open };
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
