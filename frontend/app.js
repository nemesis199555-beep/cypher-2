(() => {
  "use strict";
  let API_BASE = (localStorage.getItem("cypher_api_base_url") || window.CYPHER_API_BASE_URL || "").replace(/\/$/, "");
  const $ = (id) => document.getElementById(id);
  let preferenceRevision = 0;
  const state = { token: sessionStorage.getItem("cypher_token") || "", email: "", conversationId: sessionStorage.getItem("cypher_conversation_id") || null };

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (state.token) headers.set("Authorization", "Bearer " + state.token);
    if (options.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    let response;
    try {
      response = await fetch(API_BASE + path, { ...options, headers });
    } catch {
      throw new Error("ارتباط با سرور برقرار نشد. اتصال اینترنت و نشانی API را بررسی کن.");
    }
    if (response.status === 204) return null;
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (response.status === 401) {
        clearSession();
        showAuth();
      }
      throw new Error(data.detail || "درخواست ناموفق بود (" + response.status + ").");
    }
    return data;
  }

  function setMessage(id, message, error = false) {
    const node = $(id);
    node.textContent = message || "";
    node.classList.toggle("error", !!error);
  }

  function showAuth() {
    $("auth-panel").classList.remove("hidden");
    $("workspace").classList.add("hidden");
    $("logout-button").classList.add("hidden");
  }

  function showWorkspace(email = "") {
    $("auth-panel").classList.add("hidden");
    $("workspace").classList.remove("hidden");
    $("logout-button").classList.remove("hidden");
    $("account-label").textContent = email || "حساب متصل";
    if (state.conversationId) loadConversation();
  }

  function clearSession() {
    state.token = "";
    state.email = "";
    state.conversationId = null;
    sessionStorage.removeItem("cypher_token");
    sessionStorage.removeItem("cypher_conversation_id");
  }

  async function authenticate(mode) {
    const email = $("email").value.trim();
    const password = $("password").value;
    setMessage("auth-message", "در حال اتصال...");
    try {
      const result = await api("/v1/auth/" + mode, {
        method: "POST",
        body: JSON.stringify({ email, password }),
      });
      state.token = result.access_token;
      state.email = result.email;
      sessionStorage.setItem("cypher_token", state.token);
      showWorkspace(state.email);
      setMessage("auth-message", "");
      $("password").value = "";
    } catch (error) {
      setMessage("auth-message", error.message, true);
    }
  }

  $("server-url").value = API_BASE;
  $("save-server-url").addEventListener("click", () => {
    const value = $("server-url").value.trim().replace(/\/$/, "");
    if (value) {
      let parsed;
      try {
        parsed = new URL(value);
      } catch {
        setMessage("server-message", "نشانی سرور معتبر نیست.", true);
        return;
      }
      const localHost = ["localhost", "127.0.0.1"].includes(parsed.hostname);
      if ((parsed.protocol !== "https:" && !(localHost && parsed.protocol === "http:")) ||
          parsed.username || parsed.password || parsed.search || parsed.hash ||
          (parsed.pathname && parsed.pathname !== "/")) {
        setMessage("server-message", "سرور باید HTTPS باشد و فقط نشانی اصلی دامنه را وارد کن.", true);
        return;
      }
      API_BASE = parsed.origin;
    } else {
      API_BASE = "";
    }
    localStorage.setItem("cypher_api_base_url", API_BASE);
    setMessage("server-message", "نشانی سرور ذخیره شد.");
    checkHealth();
  });

  $("auth-form").addEventListener("submit", (event) => {
    event.preventDefault();
    authenticate("login");
  });
  $("register-button").addEventListener("click", () => authenticate("register"));
  $("show-recovery-form").addEventListener("click", () => {
    $("auth-form").classList.add("hidden");
    $("show-recovery-form").classList.add("hidden");
    $("recover-form").classList.remove("hidden");
    $("recover-email").value = $("email").value.trim();
    setMessage("recover-message", "");
  });
  $("cancel-recovery").addEventListener("click", () => {
    $("recover-form").classList.add("hidden");
    $("auth-form").classList.remove("hidden");
    $("show-recovery-form").classList.remove("hidden");
  });
  $("recover-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = $("recover-form").querySelector("button[type=submit]");
    submit.disabled = true;
    setMessage("recover-message", "در حال بازیابی حساب...");
    try {
      await api("/v1/auth/recover", {
        method: "POST",
        body: JSON.stringify({
          email: $("recover-email").value.trim(),
          code: $("recover-code").value.trim(),
          new_password: $("recover-password").value
        })
      });
      $("recover-password").value = "";
      $("recover-code").value = "";
      $("recover-form").classList.add("hidden");
      $("auth-form").classList.remove("hidden");
      $("show-recovery-form").classList.remove("hidden");
      $("email").value = $("recover-email").value.trim();
      setMessage("auth-message", "رمز عبور تغییر کرد. حالا با رمز جدید وارد شو.");
    } catch (error) {
      setMessage("recover-message", error.message, true);
    } finally {
      submit.disabled = false;
    }
  });
  $("logout-button").addEventListener("click", () => {
    clearSession();
    showAuth();
  });

  document.querySelectorAll(".nav-button").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll(".nav-button").forEach((item) => item.classList.toggle("active", item === button));
      document.querySelectorAll(".view").forEach((view) => view.classList.toggle("hidden", view.id !== button.dataset.view));
      if (button.dataset.view === "memory-view") { loadMemories(); loadPreferences(); }
      if (button.dataset.view === "learning-view") loadLearning();
      if (button.dataset.view === "security-view") setMessage("security-message", "کدهای بازیابی فقط هنگام ساخت نمایش داده می‌شوند.");
      if (button.dataset.view === "jobs-view") {
        loadJobs();
        loadRecurringJobs();
      }
    });
  });

  const learningWarningLabels = {
    step_failed: "گام ناموفق",
    step_blocked: "گام مسدودشده",
    empty_research: "پژوهش بدون منبع",
    empty_text: "خروجی متنی خالی",
  };

  function learningCard(label, value, detail = "") {
    const card = document.createElement("article");
    card.className = "learning-stat";
    const title = document.createElement("small");
    title.textContent = label;
    const metric = document.createElement("strong");
    metric.textContent = value;
    card.append(title, metric);
    if (detail) {
      const note = document.createElement("small");
      note.textContent = detail;
      card.append(note);
    }
    return card;
  }

  async function loadLearning() {
    const message = $("learning-message");
    const stats = $("learning-stats");
    const history = $("learning-history");
    const warnings = $("learning-warnings");
    const actions = $("learning-actions");
    [stats, history, warnings, actions].forEach((node) => node.replaceChildren());
    message.textContent = "در حال بارگذاری معیارهای یادگیری...";
    try {
      const data = await api("/v1/learning/summary?limit=30");
      const summary = data.summary || {};
      const counts = summary.status_counts || {};
      stats.append(
        learningCard("کل اجراهای ثبت‌شده", String(summary.total_runs ?? 0)),
        learningCard("میانگین امتیاز", summary.average_score == null ? "—" : summary.average_score + "/100"),
        learningCard("میانگین ۵ اجرای اخیر", summary.recent_average_score == null ? "—" : summary.recent_average_score + "/100"),
        learningCard("موفق / ناقص / ناموفق", [counts.passed || 0, counts.partial || 0, counts.failed || 0].join(" / "))
      );

      const runs = Array.isArray(data.history) ? data.history : [];
      if (!runs.length) {
        const empty = document.createElement("p");
        empty.className = "empty-state";
        empty.textContent = "هنوز اجرای مأموریتی برای تحلیل ثبت نشده است. پس از اجرای مأموریت‌ها، روند اینجا نمایش داده می‌شود.";
        history.append(empty);
      } else {
        runs.forEach((run) => {
          const card = document.createElement("article");
          card.className = "item-card learning-run";
          const heading = document.createElement("strong");
          const statusLabels = { passed: "موفق", partial: "ناقص", failed: "ناموفق" };
          heading.textContent = (statusLabels[run.status] || run.status) + " · امتیاز " + run.score + "/100";
          const meta = document.createElement("small");
          meta.textContent = new Date(run.created_at).toLocaleString("fa-IR") +
            " · گام موفق: " + run.completed_steps +
            " · ناموفق: " + run.failed_steps +
            " · مسدود: " + run.blocked_steps;
          const track = document.createElement("div");
          track.className = "learning-progress-track";
          const bar = document.createElement("span");
          bar.className = "learning-progress-bar";
          bar.style.width = Math.max(0, Math.min(100, Number(run.score) || 0)) + "%";
          track.append(bar);
          card.append(heading, meta, track);
          history.append(card);
        });
      }

      const warningItems = Array.isArray(summary.recurring_warnings) ? summary.recurring_warnings : [];
      if (!warningItems.length) {
        const empty = document.createElement("p");
        empty.className = "empty-state";
        empty.textContent = "هشدار پرتکراری ثبت نشده است.";
        warnings.append(empty);
      } else {
        warningItems.forEach((item) => {
          const card = document.createElement("article");
          card.className = "item-card";
          const title = document.createElement("strong");
          title.textContent = learningWarningLabels[item.code] || "هشدار ثبت‌شده";
          const meta = document.createElement("small");
          meta.textContent = "تکرار در " + item.count + " اجرا";
          card.append(title, meta);
          warnings.append(card);
        });
      }

      const recommendations = Array.isArray(summary.recommended_actions) ? summary.recommended_actions : [];
      if (!recommendations.length) {
        const empty = document.createElement("p");
        empty.className = "empty-state";
        empty.textContent = "با داده‌های فعلی پیشنهاد اصلاحی مشخصی وجود ندارد.";
        actions.append(empty);
      } else {
        recommendations.forEach((recommendation) => {
          const card = document.createElement("article");
          card.className = "item-card";
          card.textContent = recommendation;
          actions.append(card);
        });
      }
      message.textContent = runs.length
        ? "گزارش بر اساس " + runs.length + " اجرای اخیر بارگذاری شد."
        : "هنوز داده‌ای برای سنجش روند وجود ندارد.";
    } catch (error) {
      message.textContent = error.message || "بارگذاری گزارش یادگیری ناموفق بود.";
    }
  }

  $("refresh-learning").addEventListener("click", loadLearning);

  async function loadPreferences() {
    setMessage("preferences-message", "در حال بارگذاری ترجیحات...");
    try {
      const data = await api("/v1/chat/preferences");
      preferenceRevision = data.revision || 0;
      const prefs = data.preferences || {};
      $("preference-language").value = prefs.preferred_language || "";
      $("preference-style").value = prefs.response_style || "";
      $("preference-content").value = (prefs.content_preferences || []).join("\n");
      $("preference-goals").value = (prefs.learning_goals || []).join("\n");
      setMessage("preferences-message", "ترجیحات بارگذاری شد.");
    } catch (error) {
      setMessage("preferences-message", error.message, true);
    }
  }

  $("preferences-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const lines = (value) => value.split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
    const preferences = {
      preferred_language: $("preference-language").value.trim(),
      response_style: $("preference-style").value.trim(),
      content_preferences: lines($("preference-content").value),
      learning_goals: lines($("preference-goals").value)
    };
    setMessage("preferences-message", "در حال ذخیره...");
    const submit = $("preferences-form").querySelector("button[type=submit]");
    submit.disabled = true;
    try {
      const saved = await api("/v1/chat/preferences", {
        method: "PUT",
        body: JSON.stringify({ preferences, expected_revision: preferenceRevision })
      });
      preferenceRevision = saved.revision;
      setMessage("preferences-message", "ترجیحات ذخیره شد و در پاسخ‌های بعدی اعمال می‌شود.");
    } catch (error) {
      setMessage("preferences-message", error.message, true);
    } finally {
      submit.disabled = false;
    }
  });

  function showEmptyChat() {
    const history = $("chat-history");
    history.replaceChildren();
    const empty = document.createElement("div");
    empty.className = "empty-state";
    const icon = document.createElement("span");
    icon.className = "empty-icon";
    icon.textContent = "✦";
    const title = document.createElement("strong");
    title.textContent = "گفت‌وگو را شروع کن";
    const description = document.createElement("p");
    description.textContent = "پیامت را بنویس. سایفر از مدل فعال و قابلیت‌های متصل استفاده می‌کند.";
    empty.append(icon, title, description);
    history.append(empty);
  }

  async function loadConversation() {
    if (!state.conversationId) return;
    try {
      const conversation = await api("/v1/chat/" + encodeURIComponent(state.conversationId));
      $("chat-history").replaceChildren();
      conversation.messages.forEach((message) => addBubble(message.role, message.content, "", message.role === "assistant" ? { conversation_id: state.conversationId, response_hash: message.response_hash } : null));
      $("summarize-chat").disabled = conversation.messages.length < 2;
    } catch (error) {
      if (error.message.includes("Conversation not found")) {
        state.conversationId = null;
        sessionStorage.removeItem("cypher_conversation_id");
        showEmptyChat();
      } else {
        setMessage("chat-message", error.message, true);
      }
    }
  }

  $("new-chat").addEventListener("click", () => {
    state.conversationId = null;
    sessionStorage.removeItem("cypher_conversation_id");
    showEmptyChat();
    $("summarize-chat").disabled = true;
    $("chat-summary-panel").hidden = true;
    $("chat-summary-text").value = "";
    setMessage("chat-message", "گفتگوی جدید آماده است.");
  });

  $("summarize-chat").addEventListener("click", async () => {
    if (!state.conversationId) return;
    const button = $("summarize-chat");
    const save = $("save-chat-summary");
    button.disabled = true;
    setMessage("chat-message", "در حال تهیهٔ پیش‌نمایش خلاصه...");
    try {
      const result = await api("/v1/chat/" + encodeURIComponent(state.conversationId) + "/summary", { method: "POST" });
      $("chat-summary-text").value = result.summary;
      $("chat-summary-panel").hidden = false;
      save.disabled = !result.safe_to_save;
      $("chat-summary-status").textContent = result.safe_to_save
        ? "این فقط پیش‌نمایش است؛ تا وقتی تأیید نکنی چیزی در حافظه ذخیره نمی‌شود."
        : "خلاصه شامل دادهٔ حساس شناسایی‌شده است؛ آن را ویرایش کن و اطلاعات حساس را حذف کن.";
      $("chat-summary-panel").dataset.safeToSave = result.safe_to_save ? "true" : "false";
      setMessage("chat-message", "");
    } catch (error) {
      setMessage("chat-message", error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  $("save-chat-summary").addEventListener("click", async () => {
    if (!state.conversationId) return;
    const summary = $("chat-summary-text").value.trim();
    if (summary.length < 8) {
      $("chat-summary-status").textContent = "خلاصه باید حداقل ۸ نویسه داشته باشد.";
      return;
    }
    const button = $("save-chat-summary");
    button.disabled = true;
    try {
      const result = await api("/v1/chat/" + encodeURIComponent(state.conversationId) + "/summary/save", {
        method: "POST", body: JSON.stringify({ summary })
      });
      $("chat-summary-panel").hidden = true;
      setMessage("chat-message", result.saved ? "خلاصه با تأیید تو در حافظهٔ رمزگذاری‌شده ذخیره شد." : "این خلاصه قبلاً ذخیره شده بود.");
    } catch (error) {
      $("chat-summary-status").textContent = error.message;
      button.disabled = false;
    }
  });

  $("cancel-chat-summary").addEventListener("click", () => {
    $("chat-summary-panel").hidden = true;
    $("chat-summary-text").value = "";
    $("save-chat-summary").disabled = false;
  });

  function addBubble(role, content, meta = "", feedbackInfo = null) {
    const history = $("chat-history");
    const empty = history.querySelector(".empty-state");
    if (empty) empty.remove();
    const bubble = document.createElement("div");
    bubble.className = "chat-bubble " + role;
    const label = document.createElement("div");
    label.className = "chat-meta";
    label.textContent = meta || (role === "user" ? "شما" : "CYPHER");
    const body = document.createElement("div");
    body.className = "chat-content";
    body.textContent = content;
    bubble.append(label, body);
    if (role !== "user") {
      const actions = document.createElement("div");
      actions.className = "chat-actions";
      const copy = document.createElement("button");
      copy.className = "chat-copy-button";
      copy.type = "button";
      copy.textContent = "⧉";
      copy.title = "کپی پاسخ";
      copy.setAttribute("aria-label", "کپی متن پاسخ سایفر");
      copy.addEventListener("click", async () => {
        copy.disabled = true;
        try {
          await copyText(content);
          copy.textContent = "✓";
          copy.title = "کپی شد";
          setMessage("chat-message", "پاسخ سایفر در کلیپ‌بورد کپی شد.");
          window.setTimeout(() => { copy.textContent = "⧉"; copy.title = "کپی پاسخ"; }, 1800);
        } catch (error) {
          setMessage("chat-message", error.message, true);
        } finally {
          copy.disabled = false;
        }
      });
      actions.append(copy);
      if (feedbackInfo && feedbackInfo.response_hash) {
        const feedback = document.createElement("div");
        feedback.className = "chat-feedback";
        const prompt = document.createElement("small");
        prompt.textContent = "این پاسخ چقدر مفید بود؟";
        const up = document.createElement("button");
        up.type = "button";
        up.className = "feedback-vote";
        up.textContent = "👍";
        up.setAttribute("aria-label", "پاسخ مفید بود");
        const down = document.createElement("button");
        down.type = "button";
        down.className = "feedback-vote";
        down.textContent = "👎";
        down.setAttribute("aria-label", "پاسخ مفید نبود");
        const form = document.createElement("form");
        form.className = "feedback-form hidden";
        const category = document.createElement("select");
        category.setAttribute("aria-label", "دلیل بازخورد");
        [["","دلیل (اختیاری)"],["accuracy","دقت"],["clarity","وضوح"],["detail","میزان جزئیات"],["tone","لحن"],["relevance","ارتباط با درخواست"],["other","سایر"]].forEach(([value,label]) => {
          const option = document.createElement("option"); option.value = value; option.textContent = label; category.append(option);
        });
        const note = document.createElement("textarea");
        note.rows = 2; note.maxLength = 1000; note.placeholder = "توضیح کوتاه (اختیاری)";
        const send = document.createElement("button");
        send.type = "submit"; send.className = "secondary-button"; send.textContent = "ثبت بازخورد";
        form.append(category, note, send);
        const status = document.createElement("small");
        status.className = "feedback-status";
        const choose = (rating) => {
          up.disabled = true; down.disabled = true; form.dataset.rating = rating; form.classList.remove("hidden"); note.focus();
        };
        up.addEventListener("click", () => choose("up"));
        down.addEventListener("click", () => choose("down"));
        form.addEventListener("submit", async (event) => {
          event.preventDefault(); send.disabled = true; status.textContent = "در حال ثبت...";
          try {
            await api("/v1/chat/feedback", { method: "POST", body: JSON.stringify({
              conversation_id: feedbackInfo.conversation_id, response_hash: feedbackInfo.response_hash,
              rating: form.dataset.rating, category: category.value || null, note: note.value.trim()
            })});
            form.remove(); up.remove(); down.remove(); prompt.textContent = "بازخورد ثبت شد؛ در پاسخ‌های بعدی لحاظ می‌شود.";
            status.textContent = "";
          } catch (error) { status.textContent = error.message; send.disabled = false; }
        });
        feedback.append(prompt, up, down, form, status);
        actions.append(feedback);
      }
      bubble.append(actions);
    }
    history.appendChild(bubble);
    history.scrollTop = history.scrollHeight;
  }

  $("chat-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const prompt = $("chat-prompt").value.trim();
    if (!prompt) return;
    $("chat-prompt").value = "";
    addBubble("user", prompt);
    setMessage("chat-message", "در حال دریافت پاسخ...");
    const submit = $("chat-form").querySelector("button");
    submit.disabled = true;
    try {
      const result = await api("/v1/chat", {
        method: "POST",
        body: JSON.stringify({ prompt, task: $("chat-task").value, conversation_id: state.conversationId, remember: $("chat-remember").checked }),
      });
      state.conversationId = result.conversation_id;
      sessionStorage.setItem("cypher_conversation_id", state.conversationId);
      addBubble("assistant", result.content, result.provider + " · " + result.model, { conversation_id: result.conversation_id, response_hash: result.response_hash });
      setMessage("chat-message", result.memory_saved ? "این مورد با اجازهٔ تو در حافظه ذخیره شد." : "");
      $("chat-remember").checked = false;
      $("summarize-chat").disabled = false;
    } catch (error) {
      addBubble("assistant", error.message, "خطا");
      setMessage("chat-message", error.message, true);
    } finally {
      submit.disabled = false;
    }
  });

  $("agent-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const goal = $("agent-goal").value.trim();
    if (!goal) return;
    setMessage("agent-message", "سایفر در حال برنامه‌ریزی و اجراست...");
    $("agent-result").classList.add("hidden");
    try {
      const result = await api("/v1/agent/run", { method: "POST", body: JSON.stringify({ goal }) });
      const lines = [
        "وضعیت: " + result.status,
        "ارزیابی خودکار: " + result.evaluation.status + " · امتیاز " + result.evaluation.score + "/100",
        "مدل: " + result.provider + " / " + result.model,
        "پاسخ نهایی: " + (result.final_response || result.synthesis_error || "پاسخ نهایی تولید نشد."),
        ...(result.evaluation.warnings || []).map((warning) => "هشدار: " + warning),
        "گام بعدی: " + result.evaluation.next_action,
        "",
        ...result.steps.map((step) => step.step_id + " — " + step.status + (step.error_type ? " (" + step.error_type + ")" : "") + (step.result !== null && step.result !== undefined ? "\n" + JSON.stringify(step.result, null, 2) : "")),
      ];
      $("agent-result").textContent = lines.join("\n");
      $("agent-result").classList.remove("hidden");
      $("copy-agent-result").disabled = false;
      setMessage("agent-message", "اجرای مأموریت تمام شد.");
    } catch (error) {
      setMessage("agent-message", error.message, true);
    }
  });

  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const field = document.createElement("textarea");
    field.value = text;
    field.setAttribute("readonly", "");
    field.style.position = "fixed";
    field.style.opacity = "0";
    document.body.append(field);
    field.select();
    const copied = document.execCommand("copy");
    field.remove();
    if (!copied) throw new Error("کپی خودکار در این مرورگر پشتیبانی نشد.");
  }

  $("generate-recovery-codes").addEventListener("click", async () => {
    const button = $("generate-recovery-codes");
    button.disabled = true;
    setMessage("security-message", "در حال ساخت کدهای یک‌بارمصرف...");
    $("recovery-codes-panel").classList.add("hidden");
    try {
      const result = await api("/v1/auth/recovery-codes", { method: "POST" });
      $("recovery-codes-list").textContent = result.codes.join("\n");
      $("recovery-codes-panel").classList.remove("hidden");
      setMessage("security-message", "۱۰ کد ساخته شد. همین حالا آن‌ها را در محل امن ذخیره کن؛ بعداً دوباره قابل نمایش نیستند.");
    } catch (error) {
      setMessage("security-message", error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  $("copy-recovery-codes").addEventListener("click", async () => {
    const button = $("copy-recovery-codes");
    button.disabled = true;
    try {
      await copyText($("recovery-codes-list").textContent);
      button.textContent = "کپی شد ✓";
      setMessage("security-message", "کدها کپی شدند. آن‌ها را در Password Manager ذخیره کن.");
      window.setTimeout(() => { button.textContent = "کپی کدها"; }, 1800);
    } catch (error) {
      setMessage("security-message", error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  $("copy-agent-result").addEventListener("click", async () => {
    const content = $("agent-result").textContent;
    if (!content) return;
    const button = $("copy-agent-result");
    button.disabled = true;
    try {
      await copyText(content);
      button.textContent = "کپی شد ✓";
      setMessage("agent-message", "گزارش مأموریت در کلیپ‌بورد کپی شد.");
      window.setTimeout(() => { button.textContent = "کپی گزارش"; }, 1800);
    } catch (error) {
      setMessage("agent-message", error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  $("memory-search-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    await loadMemories();
  });

  $("review-memories").addEventListener("click", async () => {
    const list = $("memory-review-list");
    list.replaceChildren();
    setMessage("memory-message", "در حال بررسی موارد مشابه...");
    try {
      const result = await api("/v1/memory/review?limit=30");
      if (!result.items.length) {
        setMessage("memory-message", "مورد تکراری یا متناقضِ قابل‌تشخیصی پیدا نشد.");
        return;
      }
      result.items.forEach((candidate) => {
        const card = document.createElement("article");
        card.className = "item-card";
        const heading = document.createElement("strong");
        heading.textContent = candidate.relation === "possible_conflict"
          ? "احتمال تناقض"
          : "احتمال تکرار";
        const confidence = document.createElement("small");
        confidence.textContent = "شباهت متنی: " + Math.round(candidate.similarity * 100) + "% · فقط پیشنهاد؛ بدون تغییر خودکار";
        const first = document.createElement("p");
        first.textContent = "۱) " + candidate.left.content;
        const second = document.createElement("p");
        second.textContent = "۲) " + candidate.right.content;
        card.append(heading, confidence, first, second);
        list.append(card);
      });
      setMessage("memory-message", "بازبینی انجام شد؛ هیچ خاطره‌ای تغییر نکرد.");
    } catch (error) {
      setMessage("memory-message", error.message, true);
    }
  });

  $("memory-adaptation-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const results = $("memory-adaptation-results");
    results.replaceChildren();
    const content = $("memory-adaptation-content").value.trim();
    const tags = $("memory-adaptation-tags").value.split(",").map((value) => value.trim()).filter(Boolean);
    if (!content) return;
    const compare = event.currentTarget.querySelector('button[type="submit"]');
    compare.disabled = true;
    setMessage("memory-message", "در حال مقایسه اطلاعات جدید با حافظه...");
    try {
      const preview = await api("/v1/memory/adaptation-preview", {
        method: "POST",
        body: JSON.stringify({ content, tags }),
      });
      const intro = document.createElement("p");
      intro.className = "section-intro";
      intro.textContent = preview.matches.length
        ? "موارد نزدیک پیدا شدند. اگر اطلاعات جدید جایگزین مورد قبلی است، همان مورد را انتخاب کن؛ در غیر این صورت می‌توانی آن را جداگانه ذخیره کنی."
        : "مورد مشابهی پیدا نشد. در صورت تمایل، اطلاعات جدید را به‌عنوان خاطره‌ای مستقل ذخیره کن.";
      results.append(intro);

      const apply = async (action, memoryId, button) => {
        button.disabled = true;
        try {
          const payload = { content, tags, action };
          if (memoryId) payload.memory_id = memoryId;
          await api("/v1/memory/adaptation-apply", {
            method: "POST",
            body: JSON.stringify(payload),
          });
          setMessage("memory-message", action === "replace"
            ? "حافظهٔ قبلی با تأیید تو به‌روزرسانی شد."
            : "اطلاعات جدید با تأیید تو ذخیره شد.");
          results.replaceChildren();
          $("memory-adaptation-content").value = "";
          $("memory-adaptation-tags").value = "";
          await loadMemories();
        } catch (error) {
          setMessage("memory-message", error.message, true);
          button.disabled = false;
        }
      };

      preview.matches.forEach((match) => {
        const card = document.createElement("article");
        card.className = "item-card";
        const oldText = document.createElement("p");
        oldText.textContent = "حافظهٔ فعلی: " + match.content;
        const meta = document.createElement("small");
        meta.textContent = "برچسب‌ها: " + (match.tags || []).join(" · ");
        const replace = document.createElement("button");
        replace.className = "primary-button";
        replace.type = "button";
        replace.textContent = "تأیید و جایگزینی این حافظه";
        replace.addEventListener("click", () => apply("replace", match.memory_id, replace));
        card.append(oldText, meta, replace);
        results.append(card);
      });

      const saveNew = document.createElement("button");
      saveNew.className = "secondary-button";
      saveNew.type = "button";
      saveNew.textContent = "ذخیره به‌عنوان حافظهٔ جدید";
      saveNew.addEventListener("click", () => apply("save_new", null, saveNew));
      results.append(saveNew);
      setMessage("memory-message", "مقایسه آماده است؛ هنوز هیچ تغییری در حافظه اعمال نشده.");
    } catch (error) {
      setMessage("memory-message", error.message, true);
    } finally {
      compare.disabled = false;
    }
  });

  $("review-memory-lifecycle").addEventListener("click", async () => {
    const list = $("memory-lifecycle-list");
    list.replaceChildren();
    setMessage("memory-message", "در حال بررسی سن و تاریخ انقضای حافظه‌ها...");
    try {
      const result = await api("/v1/memory/lifecycle-review?stale_after_days=180&expiring_within_days=30&limit=50");
      if (!result.items.length) {
        setMessage("memory-message", "حافظهٔ قدیمی یا نزدیک به انقضا پیدا نشد.");
        return;
      }
      result.items.forEach((candidate) => {
        const card = document.createElement("article");
        card.className = "item-card";
        const heading = document.createElement("strong");
        heading.textContent = candidate.reason === "expiring_soon"
          ? "نزدیک به انقضا · " + candidate.days_remaining + " روز باقی‌مانده"
          : "احتمالاً قدیمی · " + candidate.age_days + " روز از ثبت";
        const body = document.createElement("p");
        body.textContent = candidate.record.content;
        const meta = document.createElement("small");
        meta.textContent = (candidate.record.tags || []).join(" · ") +
          " | ثبت: " + new Date(candidate.record.created_at).toLocaleDateString("fa-IR");
        const edit = document.createElement("button");
        edit.className = "ghost-button";
        edit.type = "button";
        edit.textContent = "بازبینی و ویرایش";
        edit.addEventListener("click", async () => {
          $("memory-query").value = "";
          await loadMemories();
          const target = [...$("memory-list").querySelectorAll(".item-card")]
            .find((node) => node.textContent.includes(candidate.record.content));
          const editButton = target?.querySelector("button");
          if (editButton) editButton.click();
          else setMessage("memory-message", "حافظه بارگذاری شد؛ از فهرست آن را ویرایش کن.");
        });
        card.append(heading, body, meta, edit);
        list.append(card);
      });
      setMessage("memory-message", "بازبینی انجام شد؛ هیچ خاطره‌ای حذف یا تغییر نکرد.");
    } catch (error) {
      setMessage("memory-message", error.message, true);
    }
  });

  async function loadMemories() {
    setMessage("memory-message", "در حال بارگذاری...");
    const query = $("memory-query").value.trim();
    const list = $("memory-list");
    list.replaceChildren();
    try {
      const result = await api("/v1/memory?query=" + encodeURIComponent(query));
      if (!result.items.length) {
        setMessage("memory-message", "موردی پیدا نشد.");
        return;
      }
      result.items.forEach((item) => {
        const card = document.createElement("article");
        card.className = "item-card";
        const text = document.createElement("p");
        text.textContent = item.content;
        const meta = document.createElement("small");
        meta.textContent = (item.tags || []).join(" · ") + "  |  " + new Date(item.created_at).toLocaleString("fa-IR");
        const edit = document.createElement("button");
        edit.className = "ghost-button";
        edit.type = "button";
        edit.textContent = "ویرایش";
        edit.addEventListener("click", () => {
          if (card.querySelector(".memory-editor")) return;
          const editor = document.createElement("div");
          editor.className = "memory-editor stack-form compact-form";
          const contentInput = document.createElement("textarea");
          contentInput.rows = 3;
          contentInput.maxLength = 16000;
          contentInput.value = item.content;
          contentInput.setAttribute("aria-label", "متن حافظه");
          const tagsInput = document.createElement("input");
          tagsInput.type = "text";
          tagsInput.maxLength = 240;
          tagsInput.value = (item.tags || []).join(", ");
          tagsInput.setAttribute("aria-label", "برچسب‌ها");
          const save = document.createElement("button");
          save.className = "primary-button";
          save.type = "button";
          save.textContent = "ذخیره تغییرات";
          const cancel = document.createElement("button");
          cancel.className = "ghost-button";
          cancel.type = "button";
          cancel.textContent = "لغو";
          cancel.addEventListener("click", () => editor.remove());
          save.addEventListener("click", async () => {
            const updatedContent = contentInput.value.trim();
            const updatedTags = tagsInput.value.split(",").map((value) => value.trim()).filter(Boolean);
            if (!updatedContent) {
              setMessage("memory-message", "متن حافظه نمی‌تواند خالی باشد.", true);
              return;
            }
            save.disabled = true;
            try {
              await api("/v1/memory/" + encodeURIComponent(item.memory_id), {
                method: "PUT",
                body: JSON.stringify({ content: updatedContent, tags: updatedTags }),
              });
              setMessage("memory-message", "حافظه با موفقیت به‌روزرسانی شد.");
              await loadMemories();
            } catch (error) {
              setMessage("memory-message", error.message, true);
            } finally {
              save.disabled = false;
            }
          });
          editor.append(contentInput, tagsInput, save, cancel);
          card.append(editor);
          contentInput.focus();
        });
        const remove = document.createElement("button");
        remove.className = "ghost-button";
        remove.type = "button";
        remove.textContent = "حذف";
        remove.addEventListener("click", async () => {
          if (!window.confirm("این مورد از حافظه حذف شود؟")) return;
          try {
            await api("/v1/memory/" + encodeURIComponent(item.memory_id), { method: "DELETE" });
            card.remove();
          } catch (error) {
            setMessage("memory-message", error.message, true);
          }
        });
        card.append(text, meta, edit, remove);
        list.append(card);
      });
      setMessage("memory-message", "");
    } catch (error) {
      setMessage("memory-message", error.message, true);
    }
  }

  $("memory-save-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const content = $("memory-content").value.trim();
    const tags = $("memory-tags").value.split(",").map((item) => item.trim()).filter(Boolean);
    try {
      await api("/v1/memory", { method: "POST", body: JSON.stringify({ content, tags }) });
      $("memory-content").value = "";
      $("memory-tags").value = "";
      setMessage("memory-message", "در حافظه ذخیره شد.");
      await loadMemories();
    } catch (error) {
      setMessage("memory-message", error.message, true);
    }
  });

  $("job-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const goal = $("job-goal").value.trim();
    const localRunAt = $("job-run-at").value;
    if (!goal) return;
    const payload = { goal };
    if (localRunAt) {
      const scheduledDate = new Date(localRunAt);
      if (Number.isNaN(scheduledDate.getTime())) {
        setMessage("jobs-message", "زمان انتخاب‌شده معتبر نیست.", true);
        return;
      }
      if (scheduledDate.getTime() <= Date.now()) {
        setMessage("jobs-message", "زمان اجرا باید در آینده باشد.", true);
        return;
      }
      payload.run_at = scheduledDate.toISOString();
    }
    try {
      await api("/v1/agent/jobs", { method: "POST", body: JSON.stringify(payload) });
      $("job-goal").value = "";
      $("job-run-at").value = "";
      setMessage("jobs-message", localRunAt ? "کار برای زمان انتخاب‌شده برنامه‌ریزی شد." : "کار در صف پس‌زمینه ثبت شد.");
      await loadJobs();
    } catch (error) {
      setMessage("jobs-message", error.message, true);
    }
  });
  $("refresh-jobs").addEventListener("click", () => {
    loadJobs();
    loadRecurringJobs();
  });

  async function loadJobs() {
    setMessage("jobs-message", "در حال بارگذاری...");
    const list = $("job-list");
    list.replaceChildren();
    try {
      const result = await api("/v1/agent/jobs");
      if (!result.items.length) {
        setMessage("jobs-message", "هنوز کاری ثبت نشده است.");
        return;
      }
      result.items.forEach((job) => {
        const card = document.createElement("article");
        card.className = "item-card";
        const title = document.createElement("strong");
        title.textContent = job.payload.goal || job.job_type;
        const status = document.createElement("small");
        status.textContent = "وضعیت: " + job.status + " · تلاش: " + job.attempts + "/" + job.max_attempts;
        card.append(title, status);
        if (job.status === "queued" && job.available_at) {
          const scheduled = document.createElement("small");
          scheduled.textContent = "زمان اجرا: " + new Date(job.available_at).toLocaleString();
          card.append(scheduled);
        }
        if (job.result) {
          const resultText = document.createElement("p");
          resultText.textContent = JSON.stringify(job.result, null, 2);
          card.append(resultText);
        }
        if (job.status === "queued") {
          const cancel = document.createElement("button");
          cancel.className = "ghost-button";
          cancel.type = "button";
          cancel.textContent = "لغو";
          cancel.addEventListener("click", async () => {
            try {
              await api("/v1/agent/jobs/" + encodeURIComponent(job.job_id), { method: "DELETE" });
              await loadJobs();
            } catch (error) {
              setMessage("jobs-message", error.message, true);
            }
          });
          card.append(cancel);
        }
        list.append(card);
      });
      setMessage("jobs-message", "");
    } catch (error) {
      setMessage("jobs-message", error.message, true);
    }
  }

  $("recurring-job-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const goal = $("recurring-job-goal").value.trim();
    const intervalSeconds = Number($("recurring-job-interval").value);
    if (!goal || !Number.isInteger(intervalSeconds) || intervalSeconds < 60 || intervalSeconds > 31536000) {
      setMessage("jobs-message", "هدف و فاصله معتبر (۶۰ تا ۳۱۵۳۶۰۰۰ ثانیه) وارد کن.", true);
      return;
    }
    const submit = $("recurring-job-form").querySelector("button[type=submit]");
    submit.disabled = true;
    try {
      await api("/v1/agent/jobs/recurring", {
        method: "POST",
        body: JSON.stringify({ goal, interval_seconds: intervalSeconds }),
      });
      $("recurring-job-goal").value = "";
      setMessage("jobs-message", "برنامه تکرارشونده ساخته شد.");
      await loadRecurringJobs();
    } catch (error) {
      setMessage("jobs-message", error.message, true);
    } finally {
      submit.disabled = false;
    }
  });

  async function loadRecurringJobs() {
    const list = $("recurring-job-list");
    list.replaceChildren();
    try {
      const result = await api("/v1/agent/jobs/recurring");
      if (!result.items.length) return;
      result.items.forEach((schedule) => {
        const card = document.createElement("article");
        card.className = "item-card";
        const title = document.createElement("strong");
        title.textContent = schedule.goal;
        const meta = document.createElement("small");
        const intervalLabel = schedule.interval_seconds % 86400 === 0
          ? (schedule.interval_seconds / 86400) + " روز"
          : schedule.interval_seconds % 3600 === 0
            ? (schedule.interval_seconds / 3600) + " ساعت"
            : schedule.interval_seconds + " ثانیه";
        meta.textContent = "فاصله: " + intervalLabel + " · وضعیت: " +
          (schedule.enabled ? "فعال" : "مکث‌شده") +
          " · نوبت بعد: " + new Date(schedule.next_run_at).toLocaleString("fa-IR");
        card.append(title, meta);
        const toggle = document.createElement("button");
        toggle.className = "ghost-button";
        toggle.type = "button";
        toggle.textContent = schedule.enabled ? "مکث" : "ادامه";
        toggle.addEventListener("click", async () => {
          try {
            await api("/v1/agent/jobs/recurring/" + encodeURIComponent(schedule.schedule_id), {
              method: "PATCH",
              body: JSON.stringify({ enabled: !schedule.enabled }),
            });
            await loadRecurringJobs();
          } catch (error) {
            setMessage("jobs-message", error.message, true);
          }
        });
        const remove = document.createElement("button");
        remove.className = "ghost-button";
        remove.type = "button";
        remove.textContent = "حذف برنامه";
        remove.addEventListener("click", async () => {
          if (!window.confirm("این برنامه تکرارشونده حذف شود؟")) return;
          try {
            await api("/v1/agent/jobs/recurring/" + encodeURIComponent(schedule.schedule_id), {
              method: "DELETE",
            });
            await loadRecurringJobs();
          } catch (error) {
            setMessage("jobs-message", error.message, true);
          }
        });
        card.append(toggle, remove);
        list.append(card);
      });
    } catch (error) {
      setMessage("jobs-message", error.message, true);
    }
  }

  async function checkHealth() {
    try {
      const response = await fetch(API_BASE + "/health");
      $("connection-state").textContent = response.ok ? "سرور متصل" : "خطای سرور";
    } catch {
      $("connection-state").textContent = "بدون اتصال";
    }
  }

  if ("serviceWorker" in navigator && location.protocol === "https:") {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
  checkHealth();
  if (state.token) {
    api("/v1/auth/me").then((user) => {
      state.email = user.email;
      showWorkspace(user.email);
    }).catch(() => showAuth());
  } else {
    showAuth();
  }
})();
