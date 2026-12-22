// Runs on the login page. It has two forms: "Log in" and "Create account".

const loginForm   = document.getElementById("login-form");
const signupForm  = document.getElementById("signup-form");
const loginError  = document.getElementById("login-error");
const signupError = document.getElementById("signup-error");
const tabs        = document.getElementById("tabs");
const tabLogin    = document.getElementById("tab-login");
const tabSignup   = document.getElementById("tab-signup");
const subtitle    = document.getElementById("login-subtitle");
const signupDone  = document.getElementById("signup-success");

// Ask the server two things: are we already logged in, and is sign-up turned on?
fetch("/api/config").then(r => r.json()).then(config => {
  fillAgencies(config.agencies || []);
  if (config.loggedIn) location.replace("/");     // skip straight to the main site
  tabs.hidden = !config.allowSignup;              // only show "Create account" if allowed
});

// ---------- The Agency drop-down (the list comes from agency.xlsx on the server) ----------

function fillAgencies(names) {
  const select = document.getElementById("agency");
  if (names.length === 0) {
    // No list on the server: let people type their agency instead
    const box = document.createElement("input");
    box.id = "agency";
    box.name = "agency";
    box.type = "text";
    box.maxLength = 120;
    box.required = true;
    select.replaceWith(box);
    return;
  }
  for (const name of names) {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    select.append(option);
  }
}

// ---------- Switching between the two forms ----------

function showTab(which) {
  const signingUp = which === "signup";
  loginForm.hidden = signingUp;
  signupForm.hidden = !signingUp;
  tabLogin.classList.toggle("active", !signingUp);
  tabSignup.classList.toggle("active", signingUp);
  subtitle.textContent = signingUp
    ? "Fill in your details to create an account."
    : "Log in to upload and browse your files.";
  loginError.hidden = true;
  signupError.hidden = true;
  signupDone.hidden = true;
  (signingUp ? signupForm.first_name : loginForm.username).focus();
}

tabLogin.onclick = () => showTab("login");
tabSignup.onclick = () => showTab("signup");

// ---------- Sending a form to the server ----------

// Sends the data as JSON. Returns { ok, data }.
async function postJson(url, body) {
  try {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    let data = {};
    try { data = await response.json(); } catch {}
    return { ok: response.ok, data };
  } catch {
    return { ok: false, data: { error: "Could not reach the server." } };
  }
}

function setBusy(button, busy, normalText, busyText) {
  button.disabled = busy;
  button.textContent = busy ? busyText : normalText;
}

// ---------- Log in ----------

loginForm.onsubmit = async event => {
  event.preventDefault();                    // stop the browser's own form submit
  loginError.hidden = true;
  const button = document.getElementById("login-button");
  setBusy(button, true, "Log in", "Logging in...");

  const result = await postJson("/api/login", {
    username: loginForm.username.value,
    password: loginForm.password.value,
  });

  if (result.ok) {
    location.replace("/");                   // success: go to the main site
    return;
  }
  loginError.textContent = result.data.error || "Could not log in.";
  loginError.hidden = false;
  loginForm.password.value = "";
  loginForm.password.focus();
  setBusy(button, false, "Log in", "Logging in...");
};

// ---------- Create account ----------

signupForm.onsubmit = async event => {
  event.preventDefault();
  signupError.hidden = true;

  if (signupForm.password.value !== signupForm.confirm.value) {
    signupError.textContent = "The two passwords don't match.";
    signupError.hidden = false;
    signupForm.confirm.value = "";
    signupForm.confirm.focus();
    return;
  }

  const button = document.getElementById("signup-button");
  setBusy(button, true, "Create account", "Creating account...");

  const result = await postJson("/api/signup", {
    first_name: signupForm.first_name.value,
    last_name: signupForm.last_name.value,
    email: signupForm.email.value,
    phone: signupForm.phone.value,
    agency: signupForm.agency.value,
    position: signupForm.position.value,
    role: signupForm.role.value,
    password: signupForm.password.value,
  });

  if (result.ok && result.data.pending) {
    // Normal case: the account now waits for an administrator.
    signupForm.reset();
    setBusy(button, false, "Create account", "Creating account...");
    showTab("login");
    signupDone.textContent = "Thank you! Your account request has been sent. " +
      "An administrator will review it, and you can log in once it is approved." +
      (result.data.username && result.data.username.includes("#")
        ? " Because this email is already used by another account, your login name is " + result.data.username + "."
        : "");
    signupDone.hidden = false;
    return;
  }
  if (result.ok) {
    location.replace("/");                   // the very first account (the administrator) is logged in at once
    return;
  }
  signupError.textContent = result.data.error || "Could not create the account.";
  signupError.hidden = false;
  setBusy(button, false, "Create account", "Creating account...");
};
