const els = {
  serviceState: document.querySelector("#serviceState"),
  modelState: document.querySelector("#modelState"),
  loginForm: document.querySelector("#loginForm"),
  loginButton: document.querySelector("#loginButton"),
  username: document.querySelector("#username"),
  password: document.querySelector("#password"),
  loginState: document.querySelector("#loginState")
};

function saveAuth(token, profile) {
  sessionStorage.setItem(AUTH_KEY, JSON.stringify({
    token,
    username: profile.username,
    displayName: profile.displayName,
    roles: profile.roles || []
  }));
}

async function enterWorkspace(token) {
  if (els.loginButton.disabled) return;
  els.loginButton.disabled = true;
  els.loginState.textContent = "正在登录...";
  try {
    const response = await api("/api/profile", { token });
    const profile = await response.json();
    saveAuth(token, profile);
    els.loginState.textContent = "登录成功，正在进入工作台";
    window.location.assign(isAdmin(profile) ? "/admin.html" : "/student.html");
  } catch (error) {
    clearAuth();
    els.loginState.textContent = `登录失败：${error.message}`;
    els.loginButton.disabled = false;
  }
}

function login(event) {
  event.preventDefault();
  const username = els.username.value.trim();
  const password = els.password.value;
  if (!username || !password) return;
  const bytes = new TextEncoder().encode(`${username}:${password}`);
  const token = btoa(Array.from(bytes, (byte) => String.fromCharCode(byte)).join(""));
  return enterWorkspace(token);
}

els.loginForm.addEventListener("submit", login);
checkHealth(els.serviceState);
setPill(els.modelState, "登录后读取", "warn");
const auth = readAuth();
if (auth?.token) enterWorkspace(auth.token);
