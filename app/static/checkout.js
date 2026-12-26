/* Twiggy Genie — Multi-Step Checkout, Live Payment Timer, Transactions & Paginated Histories */
(() => {
  const CO_STORAGE_KEY = "twiggy_active_checkout_id";
  const CO_STEP_KEY = "twiggy_checkout_step";
  const CITY_STATES = {
    Bengaluru: "Karnataka",
    Mumbai: "Maharashtra",
    Delhi: "Delhi",
    Hyderabad: "Telangana",
    Chennai: "Tamil Nadu",
    Pune: "Maharashtra",
  };

  const co = {
    step: 1,
    addresses: [],
    selectedAddr: null,
    session: null,
    payMethod: "CARD",
    payBusy: false,
    idemKey: "",
    timerHandle: null,
    lastResult: null,
    // Pagination state for all 6 history views
    pager: {
      orders: { page: 1, page_size: 10, q: "", status: "" },
      chats: { page: 1, page_size: 10, q: "" },
      groups: { page: 1, page_size: 10, status: "" },
      reviews: { page: 1, page_size: 10 },
      txns: { page: 1, page_size: 10, q: "", status: "", method: "", date_from: "", date_to: "" },
      audit: { page: 1, page_size: 10, event_type: "" },
    },
  };

  function newIdemKey() {
    if (window.crypto?.randomUUID) return window.crypto.randomUUID();
    return `idem-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }

  function updateUrlParams(patch) {
    try {
      const u = new URL(window.location.href);
      for (const [k, v] of Object.entries(patch)) {
        if (v === null || v === undefined || v === "") u.searchParams.delete(k);
        else u.searchParams.set(k, String(v));
      }
      window.history.replaceState({}, "", u.toString());
    } catch (_) {}
  }

  function coAlert(kind, msg) {
    const el = $("co-alert");
    if (!el) return;
    if (!msg) {
      el.classList.add("hidden");
      el.textContent = "";
      return;
    }
    el.className = `alert alert-${kind === "ok" ? "ok" : kind === "warn" ? "warn" : "error"}`;
    el.textContent = msg;
    el.classList.remove("hidden");
  }

  function formatMmSs(sec) {
    const s = Math.max(0, Math.floor(sec));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  }

  function stopTimer() {
    if (co.timerHandle) {
      clearInterval(co.timerHandle);
      co.timerHandle = null;
    }
  }

  function updateTimerBadge(remainingSec, expired = false) {
    const pill = $("co-timer-pill");
    if (!pill) return;
    if (co.step !== 4 || !co.session) {
      pill.classList.add("hidden");
      return;
    }
    pill.classList.remove("hidden", "warn", "urgent", "expired");
    if (expired || remainingSec <= 0) {
      pill.textContent = "EXPIRED";
      pill.classList.add("expired");
      return;
    }
    pill.textContent = `Pay in ${formatMmSs(remainingSec)}`;
    if (remainingSec <= 20) pill.classList.add("urgent");
    else if (remainingSec <= 60) pill.classList.add("warn");
  }

  function startCountdown() {
    stopTimer();
    if (!co.session || co.session.status !== "PENDING") {
      updateTimerBadge(0, co.session?.status === "EXPIRED");
      return;
    }
    const expiresAtMs = new Date(co.session.expires_at).getTime();
    const tick = async () => {
      const rem = Math.max(0, Math.floor((expiresAtMs - Date.now()) / 1000));
      updateTimerBadge(rem, rem === 0);
      const inline = $("co-pay-timer-inline");
      if (inline) inline.textContent = formatMmSs(rem);
      if (rem <= 0) {
        stopTimer();
        try {
          // Confirm server-side expiry so DB marks session & pending txn EXPIRED.
          co.session = await apiFetch(`/api/checkout/session/${encodeURIComponent(co.session.session_id)}`);
        } catch (_) {
          co.session.status = "EXPIRED";
        }
        renderStep4();
      }
    };
    tick();
    co.timerHandle = setInterval(tick, 1000);
  }

  function setStep(step) {
    co.step = step;
    try { localStorage.setItem(CO_STEP_KEY, String(step)); } catch (_) {}
    coAlert("", "");
    for (let i = 1; i <= 5; i++) {
      $(`co-step-${i}`)?.classList.toggle("hidden", i !== step);
      const btn = document.querySelector(`.co-step[data-co-step="${i}"]`);
      if (btn) {
        btn.classList.toggle("active", i === step);
        btn.classList.toggle("done", i < step);
        btn.disabled = step === 5 && i < 5;
      }
    }
    if (step === 1) { stopTimer(); updateTimerBadge(0); renderStep1(); }
    else if (step === 2) { stopTimer(); updateTimerBadge(0); renderStep2(); }
    else if (step === 3) { stopTimer(); updateTimerBadge(0); renderStep3(); }
    else if (step === 4) { renderStep4(); startCountdown(); }
    else if (step === 5) { stopTimer(); updateTimerBadge(0); renderStep5(); }
  }

  async function openCheckout(preferredStep = 1) {
    $("checkout-modal").classList.remove("hidden");
    coAlert("", "");
    if (preferredStep === 4 && co.session && co.session.status === "PENDING") {
      setStep(4);
      return;
    }
    setStep(preferredStep);
  }

  /* ---------------- Step 1: Cart Summary ---------------- */
  async function renderStep1() {
    const el = $("co-step-1");
    el.innerHTML = skeletonRows(3);
    try {
      const cart = await apiFetch("/api/cart");
      renderCart(cart);
      if (!cart.items || !cart.items.length) {
        el.innerHTML = `<div class="empty-state"><p>Your cart is empty. Browse menus or ask Genie to add items before checking out.</p>
          <button type="button" class="btn btn-primary btn-sm" id="co-empty-browse">Browse Menu</button></div>`;
        $("co-empty-browse")?.addEventListener("click", () => {
          $("checkout-modal").classList.add("hidden");
          openMenuBrowser();
        });
        return;
      }
      const tax = Math.round(cart.subtotal * 5) / 100;
      const estTotal = Math.round((cart.subtotal + cart.delivery_fee + tax) * 100) / 100;
      el.innerHTML = `
        <div class="info-card" style="margin-bottom:12px;">
          <div class="row-between">
            <strong>${escapeHtml(cart.restaurant?.name || "")}</strong>
            <span class="eta-badge">${escapeHtml(cart.eta_minutes)} min · ${escapeHtml(cart.distance_km)} km</span>
          </div>
          ${cart.items
            .map(
              (it) => `<div class="cart-item" style="border-bottom:1px dashed var(--border);padding:8px 0;">
                <img class="dish-thumb sm" src="${escapeHtml(it.image_url || "/static/images/dishes/default_meal.jpg")}" alt="${escapeHtml(it.name)}" />
                <div style="flex:1;min-width:0;">
                  <div class="cart-item-name">${escapeHtml(it.name)}</div>
                  <div class="cart-item-meta">₹${escapeHtml(it.unit_price)} each · ${escapeHtml(it.serves_label || "Serves 1")}</div>
                </div>
                <div class="qty-ctrl">
                  <button class="qty-btn" data-co-qty="${escapeHtml(it.dish_id)}" data-val="${it.quantity - 1}" type="button">−</button>
                  <span>${escapeHtml(it.quantity)}</span>
                  <button class="qty-btn" data-co-qty="${escapeHtml(it.dish_id)}" data-val="${it.quantity + 1}" type="button">+</button>
                </div>
                <strong style="min-width:64px;text-align:right;">₹${escapeHtml(it.line_total)}</strong>
              </div>`
            )
            .join("")}
          <div class="cart-totals" style="margin-top:10px;">
            <div class="row"><span>Items Subtotal</span><span>₹${escapeHtml(cart.subtotal)}</span></div>
            <div class="row"><span>Delivery Fee (${escapeHtml(cart.distance_km)} km)</span><span>₹${escapeHtml(cart.delivery_fee)}</span></div>
            <div class="row"><span>GST (5% on food)</span><span>₹${tax.toFixed(2)}</span></div>
            <div class="row grand"><span>Estimated Payable</span><span>₹${estTotal.toFixed(2)}</span></div>
          </div>
        </div>
        <div class="row-between" style="flex-wrap:wrap;gap:8px;">
          <button type="button" class="btn btn-outline" id="co-step1-close">Continue Shopping</button>
          <button type="button" class="btn btn-primary" id="co-to-step2">Choose Delivery Address →</button>
        </div>`;

      el.querySelectorAll("[data-co-qty]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          try {
            const updated = await apiFetch(`/api/cart/items/${encodeURIComponent(btn.dataset.coQty)}`, {
              method: "PATCH",
              body: JSON.stringify({ quantity: Number(btn.dataset.val) }),
            });
            renderCart(updated);
            renderStep1();
          } catch (err) {
            coAlert("error", err.message);
          }
        })
      );
      $("co-step1-close")?.addEventListener("click", () => $("checkout-modal").classList.add("hidden"));
      $("co-to-step2")?.addEventListener("click", () => setStep(2));
    } catch (err) {
      coAlert("error", err.message);
    }
  }

  /* ---------------- Step 2: Saved Addresses & Serviceability ---------------- */
  async function loadAddresses() {
    const data = await apiFetch("/api/addresses");
    co.addresses = data.addresses || [];
    return co.addresses;
  }

  function fillAddressFormFromProfile() {
    const p = state.user?.profile || {};
    if (!$("coa-name").value) $("coa-name").value = (state.user?.email || "").split("@")[0].replace(/[._-]+/g, " ");
    if (!$("coa-phone").value && p.phone) $("coa-phone").value = p.phone;
    if (!$("coa-street").value && p.street) $("coa-street").value = p.street;
    if (!$("coa-house").value && p.house_flat) $("coa-house").value = p.house_flat;
    if (!$("coa-area").value && p.area) $("coa-area").value = p.area;
    if (!$("coa-landmark").value && p.landmark) $("coa-landmark").value = p.landmark;
    if (p.city) {
      $("coa-city").value = p.city;
      if (!$("coa-state").value) $("coa-state").value = CITY_STATES[p.city] || "Karnataka";
    }
    if (!$("coa-pin").value && p.pincode) $("coa-pin").value = p.pincode;
    if (!$("coa-lat").value && p.lat != null) $("coa-lat").value = p.lat;
    if (!$("coa-lng").value && p.lng != null) $("coa-lng").value = p.lng;
  }

  function fillAddressForm(a) {
    $("coa-id").value = a.id || "";
    $("coa-label").value = a.label || "Home";
    $("coa-name").value = a.recipient_name || "";
    $("coa-phone").value = a.phone || "";
    $("coa-house").value = a.house_flat || "";
    $("coa-street").value = a.street || "";
    $("coa-area").value = a.area || "";
    $("coa-landmark").value = a.landmark || "";
    $("coa-city").value = a.city || "Bengaluru";
    $("coa-state").value = a.state || CITY_STATES[a.city] || "Karnataka";
    $("coa-pin").value = a.pincode || "";
    $("coa-lat").value = a.lat ?? "";
    $("coa-lng").value = a.lng ?? "";
    $("co-addr-form-title").textContent = "Edit saved delivery address";
    $("co-addr-details").open = true;
  }

  async function renderStep2() {
    const grid = $("co-saved-addrs");
    const svcBox = $("co-serviceability");
    svcBox.classList.add("hidden");
    grid.innerHTML = skeletonRows(2);
    fillAddressFormFromProfile();
    try {
      await loadAddresses();
      if (!co.addresses.length) {
        grid.innerHTML = `<p class="muted small" style="grid-column:1/-1;margin:0;">No saved addresses yet — add your delivery details below.</p>`;
        $("co-addr-details").open = true;
        return;
      }
      grid.innerHTML = co.addresses
        .map((a) => {
          const sel = co.selectedAddr?.id === a.id;
          return `<div class="addr-card ${sel ? "selected" : ""}" data-addr-pick="${escapeHtml(a.id)}">
            <div class="row-between">
              <strong>${escapeHtml(a.label)} · ${escapeHtml(a.recipient_name)}</strong>
              ${a.is_default ? `<span class="chip diet-veg">Default</span>` : ""}
            </div>
            <div class="small muted">${escapeHtml(a.full_address)}</div>
            <div class="small">${escapeHtml(a.phone)}</div>
            <div style="display:flex;gap:8px;margin-top:4px;flex-wrap:wrap;">
              <button type="button" class="btn btn-primary btn-sm" data-addr-use="${escapeHtml(a.id)}">Deliver Here</button>
              <button type="button" class="btn btn-outline btn-sm" data-addr-edit="${escapeHtml(a.id)}">Edit</button>
              <button type="button" class="link-btn" data-addr-del="${escapeHtml(a.id)}">Delete</button>
            </div>
          </div>`;
        })
        .join("");

      grid.querySelectorAll("[data-addr-use]").forEach((b) =>
        b.addEventListener("click", async (e) => {
          e.stopPropagation();
          const addr = co.addresses.find((x) => x.id === b.dataset.addrUse);
          if (!addr) return;
          co.selectedAddr = addr;
          await verifyServiceabilityAndStartCheckout({ address_id: addr.id });
        })
      );
      grid.querySelectorAll("[data-addr-edit]").forEach((b) =>
        b.addEventListener("click", (e) => {
          e.stopPropagation();
          const addr = co.addresses.find((x) => x.id === b.dataset.addrEdit);
          if (addr) fillAddressForm(addr);
        })
      );
      grid.querySelectorAll("[data-addr-del]").forEach((b) =>
        b.addEventListener("click", async (e) => {
          e.stopPropagation();
          const ok = await askConfirm({ title: "Delete saved address?", message: "Remove this address from your account?", confirmText: "Delete", danger: true });
          if (!ok) return;
          try {
            await apiFetch(`/api/addresses/${encodeURIComponent(b.dataset.addrDel)}`, { method: "DELETE" });
            if (co.selectedAddr?.id === b.dataset.addrDel) co.selectedAddr = null;
            toast("info", "Address deleted.", 1800);
            renderStep2();
          } catch (err) {
            coAlert("error", err.message);
          }
        })
      );
    } catch (err) {
      coAlert("error", err.message);
    }
  }

  async function verifyServiceabilityAndStartCheckout(sessionReq) {
    coAlert("", "");
    try {
      const sess = await apiFetch("/api/checkout/session", {
        method: "POST",
        body: JSON.stringify(sessionReq),
      });
      co.session = sess;
      co.selectedAddr = sess.address;
      co.idemKey = newIdemKey();
      try { localStorage.setItem(CO_STORAGE_KEY, sess.session_id); } catch (_) {}
      setStep(3);
    } catch (err) {
      coAlert("error", err.message);
    }
  }

  /* ---------------- Step 3: Full Details Review ---------------- */
  function renderStep3() {
    const el = $("co-step-3");
    if (!co.session) {
      el.innerHTML = `<div class="alert alert-warn">Select a delivery address first.</div>`;
      return;
    }
    const s = co.session;
    const addr = s.address || {};
    const items = s.cart?.items || [];
    el.innerHTML = `
      <div class="bento-row-2" style="margin-bottom:12px;">
        <div class="bento-card">
          <h4><span>Delivery Address</span><button type="button" class="link-btn" id="co-edit-addr">Edit</button></h4>
          <strong class="small">${escapeHtml(addr.label || "Home")} · ${escapeHtml(addr.recipient_name || "")}</strong>
          <div class="small muted">${escapeHtml(addr.full_address || "")}</div>
          <div class="small">Phone: <strong>${escapeHtml(addr.phone || "")}</strong></div>
          <div class="chip-row"><span class="chip diet-veg">Serviceable · ${escapeHtml(s.cart?.distance_km)} km</span><span class="chip light-chip">ETA ~${escapeHtml(s.cart?.eta_minutes)} min</span></div>
        </div>
        <div class="bento-card">
          <h4><span>Bill Summary</span><span class="demo-pill">5% GST</span></h4>
          <div class="row-between small"><span>Items Subtotal (${escapeHtml(s.cart?.item_count || 0)})</span><strong>₹${escapeHtml(s.subtotal)}</strong></div>
          <div class="row-between small"><span>Delivery Fee</span><strong>₹${escapeHtml(s.delivery_fee)}</strong></div>
          <div class="row-between small"><span>GST (${escapeHtml(s.tax_rate_pct)}%)</span><strong>₹${escapeHtml(s.tax)}</strong></div>
          <div class="row-between small"><span>Discount</span><strong>₹${escapeHtml(s.discount)}</strong></div>
          <div class="row-between" style="border-top:1px dashed var(--border);padding-top:8px;"><strong>Payable (before COD fee)</strong><strong>₹${escapeHtml(s.total)}</strong></div>
          <span class="muted small">Cash on Delivery adds ₹${escapeHtml(s.cod_fee_option)} handling fee (max ₹${escapeHtml(s.cod_max_total)}).</span>
        </div>
      </div>

      <div class="info-card" style="margin-bottom:14px;">
        <div class="row-between" style="margin-bottom:6px;">
          <strong>${escapeHtml(s.cart?.restaurant?.name || "")}</strong>
          <button type="button" class="link-btn" id="co-edit-cart">Edit items</button>
        </div>
        ${items
          .map(
            (it) => `<div class="row-between small" style="padding:6px 0;border-bottom:1px dashed var(--border);">
              <span>${escapeHtml(it.quantity)}× <strong>${escapeHtml(it.name)}</strong> <span class="muted">(₹${escapeHtml(it.unit_price)} each)</span></span>
              <strong>₹${escapeHtml(it.line_total)}</strong>
            </div>`
          )
          .join("")}
      </div>

      ${s.requires_high_value_confirm ? `<div class="alert alert-warn" style="margin-bottom:12px;">This order exceeds ₹${escapeHtml(s.high_value_threshold)}. You'll confirm this high-value amount on the payment step.</div>` : ""}

      <div class="row-between" style="flex-wrap:wrap;gap:8px;">
        <button type="button" class="btn btn-outline" id="co-back-2">← Back to Address</button>
        <button type="button" class="btn btn-primary" id="co-to-4">Continue to Payment →</button>
      </div>`;

    $("co-edit-addr")?.addEventListener("click", () => setStep(2));
    $("co-edit-cart")?.addEventListener("click", () => setStep(1));
    $("co-back-2")?.addEventListener("click", () => setStep(2));
    $("co-to-4")?.addEventListener("click", async () => {
      try {
        await apiFetch(`/api/checkout/session/${encodeURIComponent(s.session_id)}/start-payment`, {
          method: "POST",
          body: JSON.stringify({ payment_method: co.payMethod }),
        });
      } catch (_) {}
      setStep(4);
    });
  }

  /* ---------------- Step 4: Payment Options + Live Countdown Timer ---------------- */
  function buildSandboxQrHtml() {
    const bits = "1110111101010110111010010010111011110110101001011";
    return `<div class="qr-sandbox-box">
      <div class="qr-grid" aria-label="Sandbox UPI QR">${bits
        .split("")
        .map((b) => `<i class="${b === "1" ? "" : "o"}"></i>`)
        .join("")}</div>
      <div class="small">
        <strong>Sandbox UPI QR Preview</strong>
        <div class="muted">No real money is deducted. Enter any valid UPI ID (e.g. <code>rahul@okaxis</code>) to complete, or <code>fail@upi</code> to test a declined payment.</div>
      </div>
    </div>`;
  }

  function renderStep4() {
    const el = $("co-step-4");
    const s = co.session;
    if (!s) {
      el.innerHTML = `<div class="alert alert-warn">No active checkout session.</div>`;
      return;
    }
    if (s.status === "EXPIRED") {
      updateTimerBadge(0, true);
      el.innerHTML = `<div class="expired-box">
        <div class="status-pill EXPIRED">PAYMENT EXPIRED</div>
        <h3 style="margin:4px 0;">Payment timer ran out</h3>
        <p class="muted small" style="margin:0;max-width:46ch;">To protect prices and restaurant availability, payment sessions expire after 5 minutes. Your pending payment has been marked <strong>EXPIRED</strong> in Transaction History.</p>
        <div style="display:flex;gap:10px;flex-wrap:wrap;justify-content:center;margin-top:6px;">
          <button type="button" class="btn btn-primary" id="co-retry-pay">Retry Payment (New 5-min Timer)</button>
          <button type="button" class="btn btn-outline" id="co-expired-back">Back to Checkout</button>
        </div>
      </div>`;
      $("co-retry-pay")?.addEventListener("click", async () => {
        try {
          co.session = await apiFetch(`/api/checkout/session/${encodeURIComponent(s.session_id)}/retry`, { method: "POST" });
          co.idemKey = newIdemKey();
          try { localStorage.setItem(CO_STORAGE_KEY, co.session.session_id); } catch (_) {}
          toast("ok", "Started a fresh 5-minute payment session.");
          renderStep4();
          startCountdown();
        } catch (err) {
          coAlert("error", err.message);
        }
      });
      $("co-expired-back")?.addEventListener("click", () => setStep(2));
      return;
    }

    const codFee = co.payMethod === "COD" ? s.cod_fee_option : 0;
    const codAllowed = s.total <= s.cod_max_total;
    if (co.payMethod === "COD" && !codAllowed) co.payMethod = "CARD";
    const payable = Math.round((s.total + codFee) * 100) / 100;

    const methodForm =
      co.payMethod === "CARD"
        ? `<div class="auth-form">
            <label>Cardholder Name <input id="pay-card-holder" type="text" placeholder="Name on card" value="${escapeHtml(s.address?.recipient_name || "")}" required /></label>
            <label>Card Number <input id="pay-card-num" type="text" inputmode="numeric" maxlength="23" placeholder="4242 4242 4242 4242" autocomplete="off" /></label>
            <div class="grid-2">
              <label>Expiry (MM/YY) <input id="pay-card-exp" type="text" maxlength="5" placeholder="12/28" autocomplete="off" /></label>
              <label>CVV <input id="pay-card-cvv" type="password" inputmode="numeric" maxlength="4" placeholder="123" autocomplete="off" /></label>
            </div>
            <div class="muted small">Sandbox test only — raw card numbers &amp; CVV are <strong>never</strong> stored. Tip: <code>4242 4242 4242 4242</code> succeeds; a test card ending <code>0002</code> simulates a decline.</div>
          </div>`
        : co.payMethod === "UPI"
        ? `<div class="auth-form">
            <label>UPI ID <input id="pay-upi-id" type="text" placeholder="name@okhdfcbank" autocomplete="off" /></label>
            ${buildSandboxQrHtml()}
          </div>`
        : co.payMethod === "NET_BANKING"
        ? `<div class="auth-form">
            <label>Select Bank
              <select id="pay-bank-code">
                <option value="HDFC">HDFC Bank</option>
                <option value="ICICI">ICICI Bank</option>
                <option value="SBI">State Bank of India</option>
                <option value="AXIS">Axis Bank</option>
                <option value="KOTAK">Kotak Mahindra Bank</option>
              </select>
            </label>
            <div class="muted small">Sandbox authorization — marks order as PAID (Sandbox) without contacting a live bank.</div>
          </div>`
        : `<div class="alert alert-warn">Cash on Delivery adds a ₹${escapeHtml(s.cod_fee_option)} handling fee. Pay ₹${payable.toFixed(2)} to the delivery partner when your order arrives. Marked <strong>COD_PENDING</strong> until delivered.</div>`;

    const liveRemaining = Math.max(0, Math.floor((new Date(s.expires_at).getTime() - Date.now()) / 1000));
    el.innerHTML = `
      <div class="pay-layout">
        <div>
          <div class="row-between" style="margin-bottom:8px;">
            <strong class="small">Choose Payment Method</strong>
            <span class="small muted">Time left: <strong id="co-pay-timer-inline">${formatMmSs(liveRemaining)}</strong></span>
          </div>
          <div class="pay-methods">
            <button type="button" class="pay-method-btn ${co.payMethod === "CARD" ? "active" : ""}" data-pm="CARD"><strong>Credit / Debit Card</strong><span>Visa, Mastercard, RuPay</span></button>
            <button type="button" class="pay-method-btn ${co.payMethod === "UPI" ? "active" : ""}" data-pm="UPI"><strong>UPI</strong><span>ID or sandbox QR preview</span></button>
            <button type="button" class="pay-method-btn ${co.payMethod === "NET_BANKING" ? "active" : ""}" data-pm="NET_BANKING"><strong>Net Banking</strong><span>HDFC, ICICI, SBI, Axis, Kotak</span></button>
            <button type="button" class="pay-method-btn ${co.payMethod === "COD" ? "active" : ""}" data-pm="COD" ${codAllowed ? "" : "disabled"}><strong>Cash on Delivery</strong><span>${codAllowed ? `+₹${s.cod_fee_option} fee · max ₹${s.cod_max_total}` : `Unavailable above ₹${s.cod_max_total}`}</span></button>
          </div>
          <div class="info-card">${methodForm}</div>
          ${payable > s.high_value_threshold ? `<label style="display:flex;align-items:center;gap:8px;margin-top:10px;font-size:0.82rem;font-weight:600;cursor:pointer;"><input type="checkbox" id="pay-hv-confirm" /> I confirm this high-value order totaling ₹${payable.toFixed(2)} (over ₹${escapeHtml(s.high_value_threshold)}).</label>` : ""}
        </div>

        <div class="info-card" style="display:flex;flex-direction:column;gap:8px;">
          <strong style="font-size:0.9rem;">Final Amount</strong>
          <div class="row-between small"><span>Items Subtotal</span><span>₹${escapeHtml(s.subtotal)}</span></div>
          <div class="row-between small"><span>Delivery Fee</span><span>₹${escapeHtml(s.delivery_fee)}</span></div>
          <div class="row-between small"><span>GST (${escapeHtml(s.tax_rate_pct)}%)</span><span>₹${escapeHtml(s.tax)}</span></div>
          ${codFee ? `<div class="row-between small"><span>COD Handling Fee</span><span>₹${codFee.toFixed(2)}</span></div>` : ""}
          <div class="row-between" style="border-top:1px dashed var(--border);padding-top:8px;font-size:1rem;"><strong>Total</strong><strong>₹${payable.toFixed(2)}</strong></div>
          <button type="button" class="btn btn-primary btn-full" id="btn-submit-payment" style="margin-top:6px;">
            ${co.payMethod === "COD" ? `Confirm COD Order · ₹${payable.toFixed(2)}` : `Pay ₹${payable.toFixed(2)} (Sandbox)`}
          </button>
          <button type="button" class="btn btn-outline btn-full btn-sm" id="co-back-3">← Back to Review</button>
          <span class="muted small" style="text-align:center;">Protected against duplicate charges &amp; expired sessions.</span>
        </div>
      </div>`;

    el.querySelectorAll("[data-pm]").forEach((btn) =>
      btn.addEventListener("click", () => {
        co.payMethod = btn.dataset.pm;
        co.idemKey = newIdemKey();
        renderStep4();
      })
    );

    const numIn = $("pay-card-num");
    numIn?.addEventListener("input", () => {
      const digits = numIn.value.replace(/\D+/g, "").slice(0, 19);
      numIn.value = digits.replace(/(\d{4})(?=\d)/g, "$1 ").trim();
    });
    const expIn = $("pay-card-exp");
    expIn?.addEventListener("input", () => {
      const d = expIn.value.replace(/\D+/g, "").slice(0, 4);
      expIn.value = d.length >= 3 ? `${d.slice(0, 2)}/${d.slice(2)}` : d;
    });

    $("co-back-3")?.addEventListener("click", () => setStep(3));
    $("btn-submit-payment")?.addEventListener("click", submitPayment);
  }

  async function submitPayment() {
    if (co.payBusy || !co.session) return;
    coAlert("", "");
    const btn = $("btn-submit-payment");
    co.payBusy = true;
    if (btn) { btn.disabled = true; btn.textContent = "Processing..."; }

    try {
      const payload = {
        payment_method: co.payMethod,
        idempotency_key: co.idemKey || newIdemKey(),
        high_value_confirmed: Boolean($("pay-hv-confirm")?.checked),
      };
      if (co.payMethod === "CARD") {
        payload.card_holder = $("pay-card-holder")?.value.trim() || "";
        payload.card_number = $("pay-card-num")?.value.trim() || "";
        payload.card_expiry = $("pay-card-exp")?.value.trim() || "";
        payload.card_cvv = $("pay-card-cvv")?.value.trim() || "";
      } else if (co.payMethod === "UPI") {
        payload.upi_id = $("pay-upi-id")?.value.trim() || "";
      } else if (co.payMethod === "NET_BANKING") {
        payload.bank_code = $("pay-bank-code")?.value || "";
      }

      const res = await apiFetch(`/api/checkout/session/${encodeURIComponent(co.session.session_id)}/pay`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      co.lastResult = res;
      co.session = null;
      try { localStorage.removeItem(CO_STORAGE_KEY); } catch (_) {}
      stopTimer();
      renderCart(await apiFetch("/api/cart"));
      if (res.order) {
        renderOrder(res.order, { announceInChat: true });
        startOrderStream(res.order.order_id);
      }
      toast("ok", res.order?.payment_status === "PAID" ? "Payment successful! Order placed." : "Order placed (Cash on Delivery).");
      setStep(5);
    } catch (err) {
      coAlert("error", err.message);
      if (String(err.message).toLowerCase().includes("expired")) {
        co.session.status = "EXPIRED";
        stopTimer();
        renderStep4();
      }
    } finally {
      co.payBusy = false;
      if (btn && document.body.contains(btn)) {
        btn.disabled = false;
        btn.textContent = co.payMethod === "COD" ? "Confirm COD Order" : "Retry Pay (Sandbox)";
      }
    }
  }

  /* ---------------- Step 5: Order Placed Confirmation ---------------- */
  function renderStep5() {
    const el = $("co-step-5");
    const res = co.lastResult;
    if (!res || !res.order) {
      el.innerHTML = `<p class="muted">No recent order found.</p>`;
      return;
    }
    const o = res.order;
    const t = res.transaction || {};
    el.innerHTML = `
      <div class="confirm-hero">
        <div class="confirm-check">✓</div>
        <h3 style="margin:0 0 4px;">Order Placed!</h3>
        <p class="muted small" style="margin:0;">Estimated delivery in ~${escapeHtml(o.eta_minutes)} min from <strong>${escapeHtml(o.restaurant_name)}</strong>.</p>
        <div style="margin-top:8px;"><span class="status-pill ${escapeHtml(t.status || o.payment_status)}">${escapeHtml(t.status || o.payment_status)} ${t.is_sandbox ? "· Sandbox" : ""}</span></div>
      </div>

      <div class="receipt-grid">
        <div class="receipt-kv"><span>Order ID</span><strong>${escapeHtml(o.order_id)}</strong></div>
        <div class="receipt-kv"><span>Transaction Ref</span><strong>${escapeHtml(t.txn_ref || "—")}</strong></div>
        <div class="receipt-kv"><span>Payment Method</span><strong>${escapeHtml(t.payment_label || o.payment_method)}</strong></div>
        <div class="receipt-kv"><span>Final Total</span><strong>₹${escapeHtml(o.total)}</strong></div>
        <div class="receipt-kv" style="grid-column:1/-1;"><span>Delivery Address</span><strong>${escapeHtml(o.delivery_address)}${o.recipient_phone ? ` · ${escapeHtml(o.recipient_phone)}` : ""}</strong></div>
      </div>

      <div class="info-card" style="margin-bottom:14px;">
        ${(o.items || [])
          .map((i) => `<div class="row-between small" style="padding:4px 0;"><span>${escapeHtml(i.quantity)}× ${escapeHtml(i.name)}</span><strong>₹${escapeHtml(i.line_total)}</strong></div>`)
          .join("")}
        <div class="row-between small" style="border-top:1px dashed var(--border);margin-top:6px;padding-top:6px;"><span>Subtotal / Delivery / GST / COD Fee</span><span>₹${escapeHtml(o.subtotal)} / ₹${escapeHtml(o.delivery_fee)} / ₹${escapeHtml(o.tax || 0)} / ₹${escapeHtml(o.cod_fee || 0)}</span></div>
      </div>

      <div style="display:flex;gap:8px;flex-wrap:wrap;justify-content:center;">
        <button type="button" class="btn btn-primary" id="co-done-track">Track Live Order</button>
        <button type="button" class="btn btn-outline" id="co-done-txns">View Transaction History</button>
        <button type="button" class="btn btn-outline" id="co-done-more">Order More</button>
      </div>`;

    $("co-done-track")?.addEventListener("click", () => $("checkout-modal").classList.add("hidden"));
    $("co-done-txns")?.addEventListener("click", () => {
      $("checkout-modal").classList.add("hidden");
      openProfileModal("txns");
    });
    $("co-done-more")?.addEventListener("click", () => {
      $("checkout-modal").classList.add("hidden");
      openMenuBrowser();
    });
  }

  /* ---------------- Reusable Server-Side Pagination Component ---------------- */
  function renderPaginationBar(container, meta, onChange) {
    if (!container) return;
    const total = Number(meta.total_count || 0);
    const page = Number(meta.page || 1);
    const ps = Number(meta.page_size || 10);
    const totalPages = Math.max(1, Number(meta.total_pages || 1));
    if (total === 0) {
      container.innerHTML = "";
      return;
    }
    const start = (page - 1) * ps + 1;
    const end = Math.min(total, page * ps);

    const pages = [];
    const fromP = Math.max(1, page - 2);
    const toP = Math.min(totalPages, page + 2);
    for (let i = fromP; i <= toP; i++) pages.push(i);

    container.innerHTML = `
      <div class="pager-bar">
        <span class="pager-info">Showing ${start}–${end} of ${total}</span>
        <div class="pager-controls">
          <select class="mini-select" data-pg-size aria-label="Rows per page">
            ${[5, 10, 20, 50].map((n) => `<option value="${n}" ${n === ps ? "selected" : ""}>${n}/page</option>`).join("")}
          </select>
          <button type="button" class="pager-btn" data-pg="${page - 1}" ${page <= 1 ? "disabled" : ""}>Prev</button>
          ${pages.map((p) => `<button type="button" class="pager-btn ${p === page ? "active" : ""}" data-pg="${p}">${p}</button>`).join("")}
          <button type="button" class="pager-btn" data-pg="${page + 1}" ${page >= totalPages ? "disabled" : ""}>Next</button>
        </div>
      </div>`;

    container.querySelectorAll("[data-pg]").forEach((btn) =>
      btn.addEventListener("click", () => {
        const next = Number(btn.dataset.pg);
        if (next >= 1 && next <= totalPages && next !== page) onChange(next, ps);
      })
    );
    container.querySelector("[data-pg-size]")?.addEventListener("change", (e) => {
      onChange(1, Number(e.target.value));
    });
  }

  /* ---------------- Transaction Receipt Detail Modal ---------------- */
  async function openTxnDetail(txnId) {
    $("txn-detail-modal").classList.remove("hidden");
    const body = $("txn-detail-body");
    body.innerHTML = skeletonRows(3);
    try {
      const t = await apiFetch(`/api/transactions/${encodeURIComponent(txnId)}`);
      const m = t.metadata || {};
      const items = Array.isArray(m.items) ? m.items : [];
      body.innerHTML = `
        <div class="row-between" style="margin-bottom:12px;">
          <div>
            <div style="font-weight:800;font-size:1.05rem;">${escapeHtml(t.txn_ref)}</div>
            <div class="muted small">${escapeHtml(new Date(t.created_at).toLocaleString())}</div>
          </div>
          <span class="status-pill ${escapeHtml(t.status)}">${escapeHtml(t.status)}</span>
        </div>
        <div class="receipt-grid">
          <div class="receipt-kv"><span>Amount</span><strong>₹${escapeHtml(t.amount)} ${escapeHtml(t.currency)}</strong></div>
          <div class="receipt-kv"><span>Payment Method</span><strong>${escapeHtml(t.payment_label || t.payment_method)}</strong></div>
          <div class="receipt-kv"><span>Linked Order</span><strong>${escapeHtml(t.order_id || "No order created")}</strong></div>
          <div class="receipt-kv"><span>Mode</span><strong>${t.is_sandbox ? "Sandbox / Test Payment" : "Live"}</strong></div>
        </div>
        ${t.failure_reason ? `<div class="alert alert-warn" style="margin-bottom:12px;">${escapeHtml(t.failure_reason)}</div>` : ""}
        ${items.length ? `<div class="info-card" style="margin-bottom:12px;">
          <strong class="small">${escapeHtml(t.restaurant_name || m.restaurant_name || "")}</strong>
          ${items.map((i) => `<div class="row-between small" style="padding:3px 0;"><span>${escapeHtml(i.quantity)}× ${escapeHtml(i.name)}</span><span>₹${escapeHtml(i.line_total)}</span></div>`).join("")}
          <div class="muted small" style="margin-top:6px;">Subtotal ₹${escapeHtml(m.subtotal ?? "—")} · Delivery ₹${escapeHtml(m.delivery_fee ?? "—")} · GST ₹${escapeHtml(m.tax ?? "—")} · COD fee ₹${escapeHtml(m.cod_fee ?? 0)}</div>
        </div>` : ""}
        ${t.order_id ? `<button type="button" class="btn btn-primary btn-full" id="txd-open-order">Track Linked Order</button>` : ""}`;

      $("txd-open-order")?.addEventListener("click", async () => {
        try {
          const ord = await apiFetch(`/api/orders/${encodeURIComponent(t.order_id)}`);
          renderOrder(ord);
          startOrderStream(ord.order_id);
          $("txn-detail-modal").classList.add("hidden");
          $("profile-modal").classList.add("hidden");
          toast("info", "Loaded linked order in Order Tracker.");
        } catch (err) {
          toast("error", err.message);
        }
      });
    } catch (err) {
      body.innerHTML = `<div class="alert alert-error">${escapeHtml(err.message)}</div>`;
    }
  }

  /* ---------------- 6 Server-Side Paginated History Loaders ---------------- */
  async function loadTransactions() {
    const f = co.pager.txns;
    const el = $("prof-txn-list");
    const pagerEl = $("prof-txn-pager");
    el.innerHTML = skeletonRows(3);
    updateUrlParams({ view: "txns", page: f.page, ps: f.page_size, q: f.q, st: f.status, m: f.method });
    const params = new URLSearchParams({ page: f.page, page_size: f.page_size });
    if (f.q) params.set("q", f.q);
    if (f.status) params.set("status", f.status);
    if (f.method) params.set("method", f.method);
    if (f.date_from) params.set("date_from", f.date_from);
    if (f.date_to) params.set("date_to", f.date_to);
    try {
      const data = await apiFetch(`/api/transactions?${params.toString()}`);
      const items = data.items || [];
      if (!items.length) {
        el.innerHTML = `<p class="muted">No matching transactions yet. Place an order via Checkout to see receipts here.</p>`;
        renderPaginationBar(pagerEl, data, () => {});
        return;
      }
      el.innerHTML = items
        .map(
          (t) => `<div class="history-row" data-txn-open="${escapeHtml(t.id)}" style="cursor:pointer;">
            <div class="history-main">
              <div class="history-title">${escapeHtml(t.txn_ref)} · ₹${escapeHtml(t.amount)}</div>
              <div class="history-meta">${escapeHtml(t.payment_label || t.payment_method)}${t.restaurant_name ? ` · ${escapeHtml(t.restaurant_name)}` : ""}${t.order_id ? ` · Order ${escapeHtml(t.order_id.slice(0, 8))}` : ""} · ${escapeHtml(new Date(t.created_at).toLocaleString())}</div>
            </div>
            <span class="status-pill ${escapeHtml(t.status)}">${escapeHtml(t.status)}</span>
          </div>`
        )
        .join("");
      el.querySelectorAll("[data-txn-open]").forEach((row) =>
        row.addEventListener("click", () => openTxnDetail(row.dataset.txnOpen))
      );
      renderPaginationBar(pagerEl, data, (nextP, nextPs) => {
        f.page = nextP; f.page_size = nextPs; loadTransactions();
      });
    } catch (err) {
      renderRetryCard(el, err.message, loadTransactions);
    }
  }

  async function loadOrdersPaginated() {
    const f = co.pager.orders;
    const el = $("prof-order-history");
    const pagerEl = $("prof-order-pager");
    el.innerHTML = skeletonRows(3);
    updateUrlParams({ view: "orders", page: f.page, ps: f.page_size, q: f.q, st: f.status });
    const params = new URLSearchParams({ page: f.page, page_size: f.page_size });
    if (f.q) params.set("q", f.q);
    if (f.status) params.set("status", f.status);
    try {
      const data = await apiFetch(`/api/profile/order-history?${params.toString()}`);
      const orders = data.orders || [];
      if (!orders.length) {
        el.innerHTML = `<p class="muted">No orders match this filter yet.</p>`;
        renderPaginationBar(pagerEl, data, () => {});
        return;
      }
      el.innerHTML = orders
        .map((o) => {
          const itemLine = (o.items || []).map((i) => `${i.quantity}× ${escapeHtml(i.name)}`).join(", ");
          const grpBadge = o.is_group_order ? `<span class="group-badge-pill">Group: ${escapeHtml(o.group_title || o.group_share_code)}</span>` : "";
          return `<div class="history-row" style="flex-direction:column;align-items:stretch;">
            <div class="row-between">
              <div class="history-title">${escapeHtml(o.restaurant_name)} · ₹${escapeHtml(o.total)} ${grpBadge}</div>
              <div style="display:flex;gap:5px;align-items:center;">
                <span class="status-pill ${escapeHtml(o.payment_status || "")}">${escapeHtml(o.payment_status || "PENDING")}</span>
                <span class="status-pill ${o.status === "CANCELLED" ? "err" : ""}">${escapeHtml(o.status)}</span>
              </div>
            </div>
            <div class="history-meta">${escapeHtml(o.cuisine)} · ${escapeHtml(o.item_count)} item(s) · ${escapeHtml(o.payment_method || "COD")} · ${escapeHtml(new Date(o.created_at).toLocaleString())}${o.review_rating ? ` · Rated ${o.review_rating}/5` : ""}</div>
            <div class="small">${itemLine}</div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px;">
              <button class="btn btn-outline btn-sm" data-oh-reorder="${escapeHtml(o.items?.[0]?.name || "")} from ${escapeHtml(o.restaurant_name)}" type="button">Reorder</button>
              ${o.transaction_id ? `<button class="btn btn-outline btn-sm" data-oh-txn="${escapeHtml(o.transaction_id)}" type="button">Receipt</button>` : ""}
              <button class="pill-btn ${o.restaurant_sentiment === "like" ? "liked" : ""}" data-oh-sent="${escapeHtml(o.restaurant_id)}" data-val="like" type="button">Like</button>
              <button class="pill-btn ${o.restaurant_sentiment === "dislike" ? "disliked" : ""}" data-oh-sent="${escapeHtml(o.restaurant_id)}" data-val="dislike" type="button">Dislike</button>
            </div>
          </div>`;
        })
        .join("");

      el.querySelectorAll("[data-oh-reorder]").forEach((btn) =>
        btn.addEventListener("click", () => {
          $("profile-modal").classList.add("hidden");
          sendChatMessage(`Reorder ${btn.dataset.ohReorder} and show me the preview`);
        })
      );
      el.querySelectorAll("[data-oh-txn]").forEach((btn) =>
        btn.addEventListener("click", () => openTxnDetail(btn.dataset.ohTxn))
      );
      el.querySelectorAll("[data-oh-sent]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          const rid = btn.dataset.ohSent;
          const sent = btn.dataset.val;
          const active = btn.classList.contains(sent === "like" ? "liked" : "disliked");
          try {
            if (active) await apiFetch(`/api/preferences/restaurants/${encodeURIComponent(rid)}`, { method: "DELETE" });
            else await apiFetch("/api/preferences/restaurants", { method: "POST", body: JSON.stringify({ restaurant_id: rid, sentiment: sent }) });
            loadOrdersPaginated();
          } catch (err) { toast("error", err.message); }
        })
      );
      renderPaginationBar(pagerEl, data, (nextP, nextPs) => {
        f.page = nextP; f.page_size = nextPs; loadOrdersPaginated();
      });
    } catch (err) {
      renderRetryCard(el, err.message, loadOrdersPaginated);
    }
  }

  async function loadChatsPaginated() {
    const f = co.pager.chats;
    const el = $("prof-chat-history");
    const pagerEl = $("prof-chat-pager");
    el.innerHTML = skeletonRows(3);
    updateUrlParams({ view: "chats", page: f.page, ps: f.page_size, q: f.q });
    const params = new URLSearchParams({ page: f.page, page_size: f.page_size });
    if (f.q) params.set("q", f.q);
    try {
      const data = await apiFetch(`/api/chat/sessions?${params.toString()}`);
      const sessions = data.sessions || [];
      if (!sessions.length) {
        el.innerHTML = `<p class="muted">No saved chats found.</p>`;
        renderPaginationBar(pagerEl, data, () => {});
        return;
      }
      el.innerHTML = sessions
        .map(
          (s) => `<div class="history-row">
            <div class="history-main" data-ch-load="${escapeHtml(s.session_id)}">
              <div class="history-title">${escapeHtml(s.title)}</div>
              <div class="history-meta">${escapeHtml(s.message_count)} messages · ${escapeHtml(new Date(s.updated_at).toLocaleString())}</div>
            </div>
            <button class="link-btn" data-ch-del="${escapeHtml(s.session_id)}" type="button">Delete</button>
          </div>`
        )
        .join("");
      el.querySelectorAll("[data-ch-load]").forEach((row) =>
        row.addEventListener("click", async () => {
          if (await restoreChatSession(row.dataset.chLoad)) {
            $("profile-modal").classList.add("hidden");
            toast("info", "Chat restored.", 1800);
          }
        })
      );
      el.querySelectorAll("[data-ch-del]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          if (!(await askConfirm({ title: "Delete chat?", message: "Remove this conversation permanently?", confirmText: "Delete", danger: true }))) return;
          await apiFetch(`/api/chat/sessions/${encodeURIComponent(btn.dataset.chDel)}`, { method: "DELETE" });
          loadChatsPaginated();
        })
      );
      renderPaginationBar(pagerEl, data, (nextP, nextPs) => {
        f.page = nextP; f.page_size = nextPs; loadChatsPaginated();
      });
    } catch (err) {
      renderRetryCard(el, err.message, loadChatsPaginated);
    }
  }

  async function loadGroupsPaginated() {
    const f = co.pager.groups;
    const el = $("prof-group-history");
    const pagerEl = $("prof-group-pager");
    el.innerHTML = skeletonRows(2);
    updateUrlParams({ view: "groups-history", page: f.page, ps: f.page_size, st: f.status });
    const params = new URLSearchParams({ page: f.page, page_size: f.page_size });
    if (f.status) params.set("status", f.status);
    try {
      const data = await apiFetch(`/api/group-orders?${params.toString()}`);
      const groups = data.groups || [];
      if (!groups.length) {
        el.innerHTML = `<p class="muted">No group orders found.</p>`;
        renderPaginationBar(pagerEl, data, () => {});
        return;
      }
      el.innerHTML = groups
        .map(
          (g) => `<div class="history-row">
            <div class="history-main" style="cursor:default;">
              <div class="history-title">${escapeHtml(g.title)} · ${escapeHtml(g.restaurant.name)} <span class="group-code-pill">${escapeHtml(g.share_code)}</span></div>
              <div class="history-meta">${escapeHtml(g.members.length)} member(s) · ₹${escapeHtml(g.totals.grand_total)} · ${escapeHtml(g.payment_mode === "INDIVIDUAL_PAYS" ? "Individual pays" : "Host pays")}</div>
            </div>
            <span class="status-pill ${g.status === "CANCELLED" ? "err" : ""}">${escapeHtml(g.status)}</span>
          </div>`
        )
        .join("");
      renderPaginationBar(pagerEl, data, (nextP, nextPs) => {
        f.page = nextP; f.page_size = nextPs; loadGroupsPaginated();
      });
    } catch (err) {
      renderRetryCard(el, err.message, loadGroupsPaginated);
    }
  }

  async function loadReviewsPaginated() {
    const f = co.pager.reviews;
    const el = $("prof-review-history");
    const pagerEl = $("prof-review-pager");
    el.innerHTML = skeletonRows(2);
    updateUrlParams({ view: "reviews", page: f.page, ps: f.page_size });
    try {
      const data = await apiFetch(`/api/reviews?page=${f.page}&page_size=${f.page_size}`);
      const revs = data.reviews || [];
      if (!revs.length) {
        el.innerHTML = `<p class="muted">No ratings submitted yet.</p>`;
        renderPaginationBar(pagerEl, data, () => {});
        return;
      }
      el.innerHTML = revs
        .map(
          (rv) => `<div class="history-row">
            <div class="history-main" style="cursor:default;">
              <div class="history-title">${"★".repeat(rv.rating)}${"☆".repeat(5 - rv.rating)} · ${escapeHtml(rv.restaurant_name)}</div>
              <div class="history-meta">${escapeHtml((rv.tags || []).join(" · "))} ${rv.improvements ? "— " + escapeHtml(rv.improvements) : ""} · ${escapeHtml(new Date(rv.created_at).toLocaleString())}</div>
            </div>
          </div>`
        )
        .join("");
      renderPaginationBar(pagerEl, data, (nextP, nextPs) => {
        f.page = nextP; f.page_size = nextPs; loadReviewsPaginated();
      });
    } catch (err) {
      renderRetryCard(el, err.message, loadReviewsPaginated);
    }
  }

  async function loadAuditLogsPaginated() {
    const f = co.pager.audit;
    const el = $("prof-audit-list");
    const pagerEl = $("prof-audit-pager");
    el.innerHTML = skeletonRows(3);
    updateUrlParams({ view: "activity", page: f.page, ps: f.page_size, ev: f.event_type });
    const params = new URLSearchParams({ page: f.page, page_size: f.page_size });
    if (f.event_type) params.set("event_type", f.event_type);
    try {
      const data = await apiFetch(`/api/audit-logs?${params.toString()}`);
      const items = data.items || [];
      if (!items.length) {
        el.innerHTML = `<p class="muted">No safety or activity events recorded yet.</p>`;
        renderPaginationBar(pagerEl, data, () => {});
        return;
      }
      el.innerHTML = items
        .map(
          (a) => `<div class="history-row">
            <div class="history-main" style="cursor:default;">
              <div class="history-title">${escapeHtml(a.event_type)} <span class="muted small">(${escapeHtml(a.tool_name || "system")})</span></div>
              <div class="history-meta">${escapeHtml(a.reason || "Allowed")} · ${escapeHtml(new Date(a.created_at).toLocaleString())}</div>
            </div>
            <span class="status-pill ${a.allowed ? "PAID" : "FAILED"}">${a.allowed ? "ALLOWED" : "BLOCKED"}</span>
          </div>`
        )
        .join("");
      renderPaginationBar(pagerEl, data, (nextP, nextPs) => {
        f.page = nextP; f.page_size = nextPs; loadAuditLogsPaginated();
      });
    } catch (err) {
      renderRetryCard(el, err.message, loadAuditLogsPaginated);
    }
  }

  function switchOrdersSubTab(which = "orders") {
    const map = {
      orders: ["subtab-orders", "prof-order-history", "prof-order-pager", "orders-filter-bar", loadOrdersPaginated],
      chats: ["subtab-chats", "prof-chat-history", "prof-chat-pager", "chats-filter-bar", loadChatsPaginated],
      groups: ["subtab-groups", "prof-group-history", "prof-group-pager", "grphist-filter-bar", loadGroupsPaginated],
      reviews: ["subtab-reviews", "prof-review-history", "prof-review-pager", null, loadReviewsPaginated],
    };
    const chosen = map[which] ? which : "orders";
    for (const [k, [tabId, listId, pagerId, barId]] of Object.entries(map)) {
      $(tabId)?.classList.toggle("active", k === chosen);
      $(listId)?.classList.toggle("hidden", k !== chosen);
      $(pagerId)?.classList.toggle("hidden", k !== chosen);
      if (barId) $(barId)?.classList.toggle("hidden", k !== chosen);
    }
    map[chosen][4]();
  }

  function onProfileTabOpened(tabName, subTab) {
    if (tabName === "txns") { loadTransactions(); return true; }
    if (tabName === "activity") { loadAuditLogsPaginated(); return true; }
    if (tabName === "orders") { switchOrdersSubTab(subTab || "orders"); return true; }
    return false;
  }

  async function onAppReady() {
    // Resume active server-backed payment countdown timer after page refresh!
    try {
      const act = await apiFetch("/api/checkout/active");
      if (act?.session && act.session.status === "PENDING") {
        co.session = act.session;
        co.selectedAddr = act.session.address;
        co.idemKey = newIdemKey();
        if (localStorage.getItem(CO_STORAGE_KEY) === act.session.session_id && localStorage.getItem(CO_STEP_KEY) === "4") {
          $("checkout-modal").classList.remove("hidden");
          setStep(4);
        }
      }
    } catch (_) {}

    // Restore paginated history view from URL query params on refresh.
    try {
      const u = new URL(window.location.href);
      const view = u.searchParams.get("view");
      const pg = Number(u.searchParams.get("page") || 1);
      const ps = Number(u.searchParams.get("ps") || 10);
      if (view === "txns") {
        co.pager.txns.page = pg; co.pager.txns.page_size = ps;
        co.pager.txns.q = u.searchParams.get("q") || "";
        co.pager.txns.status = u.searchParams.get("st") || "";
        co.pager.txns.method = u.searchParams.get("m") || "";
        openProfileModal("txns");
      } else if (view === "activity") {
        co.pager.audit.page = pg; co.pager.audit.page_size = ps;
        co.pager.audit.event_type = u.searchParams.get("ev") || "";
        openProfileModal("activity");
      } else if (view === "orders" || view === "chats" || view === "groups-history" || view === "reviews") {
        const sub = view === "groups-history" ? "groups" : view;
        if (co.pager[sub]) { co.pager[sub].page = pg; co.pager[sub].page_size = ps; }
        openProfileModal("orders", sub);
      }
    } catch (_) {}
  }

  // Bind Checkout & Filter Events
  function bindEvents() {
    $("btn-close-checkout")?.addEventListener("click", () => {
      stopTimer();
      $("checkout-modal").classList.add("hidden");
    });
    $("btn-close-txn-detail")?.addEventListener("click", () => $("txn-detail-modal").classList.add("hidden"));
    $("btn-co-back-1")?.addEventListener("click", () => setStep(1));
    $("coa-city")?.addEventListener("change", () => {
      $("coa-state").value = CITY_STATES[$("coa-city").value] || $("coa-state").value;
    });
    $("btn-co-detect")?.addEventListener("click", () => {
      if (!navigator.geolocation) return coAlert("warn", "GPS unavailable in this browser.");
      coAlert("ok", "Detecting your GPS location...");
      navigator.geolocation.getCurrentPosition(
        async (pos) => {
          try {
            const geo = await apiFetch(`/api/location/reverse?lat=${pos.coords.latitude}&lng=${pos.coords.longitude}`);
            $("coa-lat").value = geo.lat; $("coa-lng").value = geo.lng;
            if (geo.house_flat) $("coa-house").value = geo.house_flat;
            if (geo.street) $("coa-street").value = geo.street;
            if (geo.area) $("coa-area").value = geo.area;
            if (geo.pincode) $("coa-pin").value = geo.pincode;
            if (geo.city) { $("coa-city").value = geo.city; $("coa-state").value = CITY_STATES[geo.city] || "Karnataka"; }
            coAlert("ok", `Location detected: ${geo.address}`);
          } catch (err) { coAlert("error", err.message); }
        },
        () => coAlert("warn", "Location permission denied — enter your address manually.")
      );
    });

    document.querySelectorAll(".co-step[data-co-step]").forEach((btn) =>
      btn.addEventListener("click", () => {
        const target = Number(btn.dataset.coStep);
        if (target < co.step && co.step !== 5) setStep(target);
      })
    );

    $("co-addr-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const id = $("coa-id").value.trim();
      const addrPayload = {
        label: $("coa-label").value,
        recipient_name: $("coa-name").value.trim(),
        phone: $("coa-phone").value.trim(),
        house_flat: $("coa-house").value.trim(),
        street: $("coa-street").value.trim(),
        area: $("coa-area").value.trim(),
        landmark: $("coa-landmark").value.trim(),
        city: $("coa-city").value,
        state: $("coa-state").value.trim(),
        pincode: $("coa-pin").value.trim(),
        lat: $("coa-lat").value.trim() ? Number($("coa-lat").value) : null,
        lng: $("coa-lng").value.trim() ? Number($("coa-lng").value) : null,
      };
      try {
        if (id) {
          const updated = await apiFetch(`/api/addresses/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify(addrPayload) });
          await verifyServiceabilityAndStartCheckout({ address_id: updated.id });
        } else {
          await verifyServiceabilityAndStartCheckout({
            address: addrPayload,
            save_address: Boolean($("coa-save").checked),
          });
        }
      } catch (err) {
        coAlert("error", err.message);
      }
    });

    // History filter listeners (reset page -> 1 on every filter change!)
    const debounce = (fn) => { let t; return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), 260); }; };
    $("oh-search")?.addEventListener("input", debounce((e) => { co.pager.orders.q = e.target.value.trim(); co.pager.orders.page = 1; loadOrdersPaginated(); }));
    $("oh-status")?.addEventListener("change", (e) => { co.pager.orders.status = e.target.value; co.pager.orders.page = 1; loadOrdersPaginated(); });
    $("ch-search")?.addEventListener("input", debounce((e) => { co.pager.chats.q = e.target.value.trim(); co.pager.chats.page = 1; loadChatsPaginated(); }));
    $("gh-status")?.addEventListener("change", (e) => { co.pager.groups.status = e.target.value; co.pager.groups.page = 1; loadGroupsPaginated(); });
    $("txn-search")?.addEventListener("input", debounce((e) => { co.pager.txns.q = e.target.value.trim(); co.pager.txns.page = 1; loadTransactions(); }));
    $("txn-status")?.addEventListener("change", (e) => { co.pager.txns.status = e.target.value; co.pager.txns.page = 1; loadTransactions(); });
    $("txn-method")?.addEventListener("change", (e) => { co.pager.txns.method = e.target.value; co.pager.txns.page = 1; loadTransactions(); });
    $("txn-from")?.addEventListener("change", (e) => { co.pager.txns.date_from = e.target.value; co.pager.txns.page = 1; loadTransactions(); });
    $("txn-to")?.addEventListener("change", (e) => { co.pager.txns.date_to = e.target.value; co.pager.txns.page = 1; loadTransactions(); });
    $("txn-clear-filters")?.addEventListener("click", () => {
      co.pager.txns = { page: 1, page_size: 10, q: "", status: "", method: "", date_from: "", date_to: "" };
      $("txn-search").value = ""; $("txn-status").value = ""; $("txn-method").value = "";
      $("txn-from").value = ""; $("txn-to").value = "";
      loadTransactions();
    });
    $("aud-event")?.addEventListener("change", (e) => { co.pager.audit.event_type = e.target.value; co.pager.audit.page = 1; loadAuditLogsPaginated(); });
  }

  bindEvents();
  window.TwiggyCheckout = {
    openCheckout,
    openTxnDetail,
    switchOrdersSubTab,
    onProfileTabOpened,
    onAppReady,
    loadTransactions,
  };
})();
