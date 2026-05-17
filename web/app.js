const translations = {
  "zh-CN": {
    brandSubtitle: "手机认证控制",
    pcStatus: "电脑状态",
    connectionStatus: "连接状态",
    powerProtection: "电源保护",
    phoneConnection: "手机连接",
    unlockPc: "解锁电脑",
    lockPc: "锁定电脑",
    disconnectTimeout: "断开超时",
    accessToken: "访问 Token",
    save: "保存",
    tokenPlaceholder: "输入服务端 Token",
    locked: "已锁定",
    unlocked: "已解锁",
    connected: "已连接",
    disconnected: "未连接",
    powerProtected: "已保护",
    sleepingAllowed: "允许睡眠",
    phoneConnected: "手机已连接",
    phoneDisconnected: "手机未连接",
    tokenSaved: "Token 已保存，现在可以点击按钮了。",
    tokenMissing: "请先输入并保存 Token。",
    sendingUnlock: "正在发送解锁请求...",
    sendingLock: "正在发送锁定请求...",
    authAcceptedUnlock: "已通过认证，电脑正在解锁。",
    authAcceptedLock: "已通过认证，电脑正在锁定。",
    badToken: "Token 不正确，请重新输入。",
    unknownDevice: "这台手机还未被允许，请清空旧设备后重试。",
    missingDeviceId: "设备标识缺失，请刷新页面后重试。",
    unsupported: "服务端不支持这个请求。",
    authenticateFirst: "连接已重置，请重新点一次按钮完成认证。",
    socketClosed: "连接已断开，正在重连...",
    socketOpen: "连接成功。",
    autoAuthReady: "已完成静默认证，现在点按钮会更快。",
    autoAuthPending: "正在静默认证...",
  },
  "en-US": {
    brandSubtitle: "Mobile Auth Control",
    pcStatus: "PC Status",
    connectionStatus: "Connection",
    powerProtection: "Power Protection",
    phoneConnection: "Phone Connection",
    unlockPc: "Unlock PC",
    lockPc: "Lock PC",
    disconnectTimeout: "Disconnect Timeout",
    accessToken: "Access Token",
    save: "Save",
    tokenPlaceholder: "Enter server token",
    locked: "Locked",
    unlocked: "Unlocked",
    connected: "Connected",
    disconnected: "Disconnected",
    powerProtected: "Protected",
    sleepingAllowed: "Sleeping Allowed",
    phoneConnected: "Phone Connected",
    phoneDisconnected: "Phone Disconnected",
    tokenSaved: "Token saved. You can use the buttons now.",
    tokenMissing: "Please enter and save the token first.",
    sendingUnlock: "Sending unlock request...",
    sendingLock: "Sending lock request...",
    authAcceptedUnlock: "Authenticated. Unlocking PC.",
    authAcceptedLock: "Authenticated. Locking PC.",
    badToken: "Token is incorrect. Please enter it again.",
    unknownDevice: "This phone is not approved yet. Clear old devices and try again.",
    missingDeviceId: "Missing device id. Refresh the page and try again.",
    unsupported: "The server rejected this request.",
    authenticateFirst: "The connection was reset. Tap once to authenticate again.",
    socketClosed: "Connection closed. Reconnecting...",
    socketOpen: "Connected.",
    autoAuthReady: "Silent auth complete. Buttons will be faster now.",
    autoAuthPending: "Authenticating in background...",
  },
};

const state = {
  socket: null,
  connected: false,
  locked: true,
  powerProtected: false,
  phoneConnected: false,
  sessionId: "--",
  disconnectTimeout: 300,
  reconnectTimer: null,
  language: getLanguage(),
  feedback: "",
  feedbackKind: "info",
  pendingAction: null,
  authorized: false,
  autoAuthInFlight: false,
};

const els = {
  lockState: document.querySelector("#lockState"),
  connectionState: document.querySelector("#connectionState"),
  powerState: document.querySelector("#powerState"),
  phoneState: document.querySelector("#phoneState"),
  sessionId: document.querySelector("#sessionId"),
  disconnectTimeout: document.querySelector("#disconnectTimeout"),
  unlockButton: document.querySelector("#unlockButton"),
  lockButton: document.querySelector("#lockButton"),
  tokenForm: document.querySelector("#tokenForm"),
  tokenInput: document.querySelector("#tokenInput"),
  languageToggle: document.querySelector("#languageToggle"),
  feedbackBanner: document.querySelector("#feedbackBanner"),
  i18nNodes: document.querySelectorAll("[data-i18n]"),
};

function getDictionary() {
  return translations[state.language] || translations["en-US"];
}

function getLanguage() {
  const saved = localStorage.getItem("lock_touch_language");
  return saved && saved.toLowerCase().startsWith("en") ? "en-US" : "zh-CN";
}

function setLanguage(language) {
  state.language = language;
  localStorage.setItem("lock_touch_language", language);
  document.documentElement.lang = language === "zh-CN" ? "zh-CN" : "en";
  renderStaticText();
  render();
}

function toggleLanguage() {
  setLanguage(state.language === "zh-CN" ? "en-US" : "zh-CN");
}

function setFeedback(message, kind = "info") {
  state.feedback = message;
  state.feedbackKind = kind;
  render();
}

function getDeviceId() {
  let deviceId = localStorage.getItem("lock_touch_device_id");
  if (!deviceId) {
    deviceId = crypto.randomUUID();
    localStorage.setItem("lock_touch_device_id", deviceId);
  }
  return deviceId;
}

function getToken() {
  return localStorage.getItem("lock_touch_token") || "";
}

function setToken(token) {
  localStorage.setItem("lock_touch_token", token.trim());
}

function wsUrl() {
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const webPort = Number(location.port || (location.protocol === "https:" ? "443" : "80"));
  const socketPort = Number.isFinite(webPort) && webPort > 0 ? webPort + 1 : 8765;
  return `${protocol}//${location.hostname}:${socketPort}`;
}

function renderStaticText() {
  const dict = getDictionary();
  document.title = "Lock Touch";
  for (const node of els.i18nNodes) {
    const key = node.dataset.i18n;
    if (dict[key]) {
      node.textContent = dict[key];
    }
  }
  els.tokenInput.placeholder = dict.tokenPlaceholder;
}

function render() {
  const dict = getDictionary();
  els.lockState.textContent = state.locked ? dict.locked : dict.unlocked;
  els.lockState.className = state.locked ? "locked" : "unlocked";
  els.connectionState.textContent = state.connected ? dict.connected : dict.disconnected;
  els.connectionState.className = state.connected ? "connected" : "disconnected";
  els.powerState.textContent = state.powerProtected ? dict.powerProtected : dict.sleepingAllowed;
  els.powerState.className = state.powerProtected ? "connected" : "disconnected";
  els.phoneState.textContent = state.phoneConnected ? dict.phoneConnected : dict.phoneDisconnected;
  els.phoneState.className = state.phoneConnected ? "connected" : "disconnected";
  els.sessionId.textContent = state.sessionId;
  els.disconnectTimeout.textContent = `${state.disconnectTimeout}s`;
  els.feedbackBanner.textContent = state.feedback;
  els.feedbackBanner.className = `feedback-banner ${state.feedback ? "show" : ""} ${state.feedbackKind}`;
  els.unlockButton.disabled = !state.connected;
  els.lockButton.disabled = !state.connected;
}

function connect() {
  clearTimeout(state.reconnectTimer);
  const socket = new WebSocket(wsUrl());
  state.socket = socket;

  socket.addEventListener("open", () => {
    state.connected = true;
    state.authorized = false;
    state.autoAuthInFlight = false;
    setFeedback(getDictionary().socketOpen, "success");
    sendPing();
    maybeAutoAuthenticate();
  });

  socket.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);
    if (message.type === "hello") {
      state.sessionId = message.session_id || "--";
    }
    if (message.type === "auth_result") {
      state.autoAuthInFlight = false;
      if (message.ok) {
        state.authorized = true;
        const action = message.action || state.pendingAction;
        if (action === "lock") {
          setFeedback(getDictionary().authAcceptedLock, "success");
        } else if (action === "unlock") {
          setFeedback(getDictionary().authAcceptedUnlock, "success");
        } else {
          setFeedback(getDictionary().autoAuthReady, "success");
        }
        state.pendingAction = null;
      } else {
        const reasonMap = {
          bad_token: getDictionary().badToken,
          unknown_device: getDictionary().unknownDevice,
          missing_device_id: getDictionary().missingDeviceId,
        };
        setFeedback(reasonMap[message.reason] || getDictionary().unsupported, "error");
        state.pendingAction = null;
        state.authorized = false;
      }
    }
    if (message.type === "control_result" && message.ok) {
      setFeedback(message.action === "lock" ? getDictionary().authAcceptedLock : getDictionary().authAcceptedUnlock, "success");
      state.pendingAction = null;
    }
    if (message.type === "error") {
      setFeedback(message.message === "Authenticate first" ? getDictionary().authenticateFirst : (message.message || getDictionary().unsupported), "error");
      state.pendingAction = null;
      if (message.message === "Authenticate first") {
        state.authorized = false;
      }
    }
    if (typeof message.locked === "boolean") {
      state.locked = message.locked;
    }
    if (typeof message.power_protected === "boolean") {
      state.powerProtected = message.power_protected;
    }
    if (typeof message.phone_connected === "boolean") {
      state.phoneConnected = message.phone_connected;
    }
    if (message.disconnect_timeout) {
      state.disconnectTimeout = message.disconnect_timeout;
    }
    render();
  });

  socket.addEventListener("close", () => {
    state.connected = false;
    state.phoneConnected = false;
    state.sessionId = "--";
    state.authorized = false;
    state.autoAuthInFlight = false;
    setFeedback(getDictionary().socketClosed, "error");
    state.reconnectTimer = setTimeout(connect, 1600);
  });

  socket.addEventListener("error", () => {
    socket.close();
  });
}

function sendPing() {
  if (state.socket?.readyState === WebSocket.OPEN) {
    state.socket.send(JSON.stringify({ type: "ping" }));
  }
  setTimeout(sendPing, 10000);
}

function maybeAutoAuthenticate() {
  const token = getToken();
  if (!token || state.authorized || state.autoAuthInFlight || state.socket?.readyState !== WebSocket.OPEN) {
    return;
  }
  state.autoAuthInFlight = true;
  setFeedback(getDictionary().autoAuthPending, "info");
  state.socket.send(
    JSON.stringify({
      type: "auth",
      auth: false,
      token,
      device_id: getDeviceId(),
    }),
  );
}

function sendAuth(shouldUnlock) {
  const token = getToken();
  if (!token) {
    setFeedback(getDictionary().tokenMissing, "error");
    els.tokenInput.focus();
    return;
  }
  if (state.socket?.readyState !== WebSocket.OPEN) {
    setFeedback(getDictionary().socketClosed, "error");
    return;
  }

  setFeedback(shouldUnlock ? getDictionary().sendingUnlock : getDictionary().sendingLock, "info");
  state.pendingAction = shouldUnlock ? "unlock" : "lock";
  if (state.authorized) {
    state.socket.send(JSON.stringify({ type: "control", action: state.pendingAction }));
    return;
  }
  state.socket.send(
    JSON.stringify({
      type: "auth",
      auth: shouldUnlock,
      token,
      device_id: getDeviceId(),
    }),
  );
}

els.unlockButton.addEventListener("click", () => sendAuth(true));
els.lockButton.addEventListener("click", () => sendAuth(false));
els.languageToggle.addEventListener("click", toggleLanguage);

els.tokenForm.addEventListener("submit", (event) => {
  event.preventDefault();
  setToken(els.tokenInput.value);
  state.authorized = false;
  state.autoAuthInFlight = false;
  setFeedback(getDictionary().tokenSaved, "success");
  render();
  maybeAutoAuthenticate();
});

els.tokenInput.value = getToken();
renderStaticText();
render();
connect();
