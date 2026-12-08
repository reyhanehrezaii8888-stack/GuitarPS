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
