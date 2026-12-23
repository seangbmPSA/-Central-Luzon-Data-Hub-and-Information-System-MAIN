// This file runs in the browser on the main page.
// It talks to server.py using fetch().

// Grab the page elements we need to work with
const fileList = document.getElementById("file-list");
const emptyMsg = document.getElementById("empty");
const countEl = document.getElementById("count");
const searchBox = document.getElementById("search");
const sortBox = document.getElementById("sort");
const limitEl = document.getElementById("limit");
const breadcrumb = document.getElementById("breadcrumb");
const filesError = document.getElementById("files-error");
const connectCard = document.getElementById("drive-connect");
const connectStatus = document.getElementById("connect-status");
const connectButton = document.getElementById("connect-button");
let connectTimer = null;
const sidebar = document.getElementById("sidebar");
const backdrop = document.getElementById("sidebar-backdrop");
const pageTitle = document.getElementById("page-title");

let rootFiles = [];                                   // files at the top of the drive (used for the dashboard numbers)
let listing = { path: "", folders: [], files: [] };   // the folder shown on My files
let currentPath = "";                                 // which folder of the drive My files is showing
let isAdmin = false;
let myRole = "";                                       // "admin", "data_owner" or "data_steward"
let maxUploadMb = 50;
let myUsername = "";
let dashboardInfo = null;                              // numbers from /api/dashboard (administrators and Data Owners)
let agencyNames = [];                                  // the agency list, for the administrators' Edit form
const ROLE_LABELS = { admin: "Administrator", data_owner: "Data Owner", data_steward: "Data Steward" };
let driveUrl = "";

// ---------- Talking to the server ----------

// Like fetch(), but if the server says "you're not logged in", go to the login page.
async function api(url, options) {
  const response = await fetch(url, options);
  if (response.status === 401) {
    location.href = "/login.html";
    throw new Error("Not logged in");
  }
  return response;
}

// Sends data as JSON with a POST request. Returns { ok, data }.
async function sendJson(url, body) {
  try {
    const response = await api(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    let data = {};
    try { data = await response.json(); } catch { }
    return { ok: response.ok, data };
  } catch (error) {
    const message = error.message === "Not logged in" ? "Please log in again." : "Could not reach the server.";
    return { ok: false, data: { error: message } };
  }
}

// Shows a green or red message under a form.
function showFeedback(element, text, ok) {
  element.textContent = text;
  element.className = "form-message " + (ok ? "ok" : "error");
  element.hidden = false;
}

// ---------- Helpers ----------

// 1536000 -> "1.5 MB"
function formatSize(bytes) {
  const units = ["B", "KB", "MB", "GB"];
  let i = 0;
  while (bytes >= 1024 && i < units.length - 1) { bytes /= 1024; i++; }
  return (i === 0 ? bytes : bytes.toFixed(1)) + " " + units[i];
}

// 1700000000 (seconds) -> "5 min ago"
function timeAgo(seconds) {
  const diff = Date.now() / 1000 - seconds;
  if (diff < 60) return "just now";
  if (diff < 3600) return Math.floor(diff / 60) + " min ago";
  if (diff < 86400) return Math.floor(diff / 3600) + " hr ago";
  if (diff < 7 * 86400) return Math.floor(diff / 86400) + " days ago";
  return new Date(seconds * 1000).toLocaleDateString();
}

// Which group a file belongs to, based on its extension
const TYPE_GROUPS = {
  Images: ["png", "jpg", "jpeg", "gif", "webp", "svg", "bmp"],
  Documents: ["pdf", "doc", "docx", "txt", "md", "xls", "xlsx", "csv", "ppt", "pptx"],
  Video: ["mp4", "mov", "webm", "mkv", "avi"],
  Audio: ["mp3", "wav", "ogg", "m4a", "flac"],
  Archives: ["zip", "rar", "7z", "tar", "gz"],
};
const GROUP_ICONS = { Images: "🖼️", Documents: "📄", Video: "🎬", Audio: "🎵", Archives: "🗜️", Other: "📁" };

function groupOf(name) {
  const ext = name.includes(".") ? name.split(".").pop().toLowerCase() : "";
  for (const group in TYPE_GROUPS) {
    if (TYPE_GROUPS[group].includes(ext)) return group;
  }
  return "Other";
}

// ---------- Pages (the left sidebar links) ----------
// Each page is a <section id="view-NAME">. The link's address (#NAME) decides which one is shown.

const TITLES = {
  home: "Home",
  dashboard: "Dashboard",
  files: "My files",
  about: "About CLDHIS",
  help: "Help & FAQ",
  contact: "Contact us",
  profile: "My profile",
  admin: "Account requests",
  messages: "Messages",
  trash: "Trash",
  submissions: "My submissions",
  review: "For approval",
};

function showView() {
  let name = location.hash.slice(1);
  if (!(name in TITLES) || ((name === "admin" || name === "messages" || name === "trash") && !isAdmin)) name = "home";
  if ((name === "submissions" && myRole !== "data_steward") ||
    (name === "review" && myRole !== "admin" && myRole !== "data_owner")) name = "home";
  if (name === "dashboard" && window.loadDatasetsList) window.loadDatasetsList();

  for (const view of document.querySelectorAll(".view")) {
    view.hidden = view.id !== "view-" + name;
  }
  for (const link of document.querySelectorAll(".sidebar-nav a")) {
    link.classList.toggle("active", link.dataset.view === name);
  }
  pageTitle.textContent = TITLES[name];
  document.title = TITLES[name] + " · CLDHIS";
  closeMenu();
  window.scrollTo(0, 0);
  if (name === "admin") loadAccounts();
  if (name === "messages") loadMessages();
  if (name === "trash") loadTrash();
  if (name === "submissions") loadSubmissions();
  if (name === "review") loadReview();
}

// On phones the sidebar slides in and out
function openMenu() {
  sidebar.classList.add("open");
  backdrop.hidden = false;
  document.body.classList.add("menu-open");
}
function closeMenu() {
  sidebar.classList.remove("open");
  backdrop.hidden = true;
  document.body.classList.remove("menu-open");
}
document.getElementById("menu-button").onclick = openMenu;
backdrop.onclick = closeMenu;
document.addEventListener("keydown", e => { if (e.key === "Escape") closeMenu(); });
window.addEventListener("hashchange", showView);

// ---------- Who am I? ----------

function setText(id, text) {
  document.getElementById(id).textContent = text || "—";
}

function showAccount(me) {
  const fullName = [me.firstName, me.lastName].filter(Boolean).join(" ") || me.username;
  const firstLetter = (me.firstName || me.username || "?")[0];
  const lastLetter = (me.lastName || "")[0] || "";
  const initials = (firstLetter + lastLetter).toUpperCase();

  document.getElementById("greeting").textContent = "Welcome back, " + (me.firstName || me.username) + "!";
  document.getElementById("avatar").textContent = initials || "?";
  document.getElementById("sidebar-name").textContent = fullName;
  document.getElementById("sidebar-username").textContent = me.username.includes("@") ? me.username : "@" + me.username;

  setText("profile-first", me.firstName);
  setText("profile-last", me.lastName);
  setText("profile-email", me.email);
  setText("profile-phone", me.phone);
  setText("profile-agency", me.agency);
  setText("profile-position", me.position);
  setText("profile-role", ROLE_LABELS[me.role] || "");
  setText("profile-username", me.username);
  document.getElementById("contact-email").textContent = me.email || "your email address";

  fillDashboardSpaces(me.dashboardUrl, me.dashboardBlocked);

  // "Upload files" buttons open the PSA drive in a new tab
  driveUrl = me.driveUrl || "";
  for (const link of document.querySelectorAll(".js-drive")) {
    if (driveUrl) link.href = driveUrl;
  }

  // The "Upload files" buttons open the person's own agency folder in the drive (the folder My files lists),
  // or the general drive link for accounts without an agency folder
  // Data Stewards don't upload straight to the drive: their files go to a Data Owner for approval first
  myRole = me.role || "";
  myUsername = me.username;
  agencyNames = me.agencies || [];
  maxUploadMb = me.maxUploadMb || 50;
  for (const link of document.querySelectorAll("[data-upload]")) {
    const target = me.myFilesUrl || driveUrl;
    if (myRole === "data_steward") {
      link.href = "#submissions";
      link.removeAttribute("target");
      link.removeAttribute("rel");
    } else if (target) {
      link.href = target;
    }
  }
  const isReviewer = myRole === "admin" || myRole === "data_owner";
  document.getElementById("nav-submissions").hidden = myRole !== "data_steward";
  document.getElementById("nav-review").hidden = !isReviewer;
  document.getElementById("submit-agency").textContent = me.agency || "your agency";
  document.getElementById("submit-max").textContent = maxUploadMb;
  if (myRole === "data_steward") loadSubmissions();       // fills the red number for files returned to you
  if (isReviewer) loadReview();                           // ... and for files waiting for your decision
  renderStatCards();
  loadDashboardStats();
  setInterval(loadDashboardStats, 300000);                // refresh the numbers every 5 minutes
  showView();                                             // in case the page was opened directly on #submissions or #review

  // Administrators get the "Account requests" page
  isAdmin = Boolean(me.isAdmin);
  document.getElementById("nav-admin").hidden = !isAdmin;
  document.getElementById("nav-messages").hidden = !isAdmin;
  document.getElementById("nav-trash").hidden = !isAdmin;
  if (isAdmin) {
    loadAccounts();
    checkMessages();
    setInterval(checkMessages, 60000);      // look for new messages every minute
    showView();            // in case the page was opened directly on #admin
  }
}

// ---------- Dashboard space ----------
// Every element marked data-dash is a dashboard space. It shows a placeholder,
// or your live dashboard if DASHBOARD_URL is set in server.py.

// Shown instead of the dashboard when its website refuses to appear inside CLDHIS
function showDashboardLink(space, url) {
  space.innerHTML = "";
  space.classList.remove("has-frame");

  const box = document.createElement("div");
  box.className = "dash-placeholder";
  const icon = document.createElement("div");
  icon.className = "dash-icon";
  icon.textContent = "📊";
  const title = document.createElement("h3");
  title.textContent = "Open the dashboard in Power BI";
  const note = document.createElement("p");
  note.textContent = "Power BI doesn't allow this dashboard to be shown inside CLDHIS. " +
    "Use the button to see the publication in Power BI.";
  const open = document.createElement("a");
  open.className = "button primary";
  open.href = url;
  open.target = "_blank";
  open.rel = "noopener";
  open.textContent = "Open in Power BI";
  open.style.marginTop = "14px";
  box.append(icon, title, note, open);
  space.append(box);
}

// blocked: true = the dashboard's website refuses to be framed, false = it allows it, null = unknown
function fillDashboardSpaces(url, blocked = null) {
  for (const space of document.querySelectorAll("[data-dash]")) {
    space.innerHTML = "";
    space.classList.toggle("has-frame", Boolean(url));

    if (url && blocked === true || url.includes("app.powerbi.com/links/")) {
      showDashboardLink(space, url);
    } else if (url) {
      const frame = document.createElement("iframe");
      // If it never finishes loading, offer the button instead of an empty box
      const giveUp = setTimeout(() => showDashboardLink(space, url), 20000);
      frame.addEventListener("load", () => clearTimeout(giveUp));
      frame.src = url;
      frame.title = "CLDHIS dashboard";
      frame.loading = "lazy";
      frame.referrerPolicy = "no-referrer";
      frame.setAttribute("sandbox", "allow-scripts allow-same-origin allow-popups allow-forms");
      space.append(frame);
    } else {
      space.innerHTML =
        '<div class="dash-placeholder">' +
        '<div class="dash-icon">📊</div>' +
        '<h3>Dashboard space</h3>' +
        '<p>This area is reserved for charts, maps and reports.</p>' +
        '<p>To show a live dashboard here, set <code>DASHBOARD_URL</code> at the top of <code>server.py</code>.</p>' +
        '</div>';
    }
  }
}

// ---------- Dashboard numbers ----------

// ----- The number cards on Home and Dashboard (different for each role) -----

function statCards() {
  if (myRole === "admin") {
    const drive = dashboardInfo && dashboardInfo.drive;
    const rejected = dashboardInfo && dashboardInfo.submissions ? dashboardInfo.submissions.rejected : "…";
    let files = "…", size = "…", largest = "…", last = "…";
    let filesNote = "in the administrator folder", sizeNote = "across all files in the folder";
    let largestNote = "", lastNote = "";
    if (drive && drive.error) {                          // not connected yet, or the drive can't be reached
      files = size = largest = last = "—";
      filesNote = drive.needsConnect ? "Connect to the PSA drive on My files" : drive.error;
      sizeNote = largestNote = lastNote = "";
    } else if (drive) {
      const more = drive.partial ? "+" : "";             // a huge folder was only read in part
      files = drive.files + more;
      size = formatSize(drive.size);
      largest = drive.largest ? formatSize(drive.largest.size) : "—";
      largestNote = drive.largest ? drive.largest.name : "No files yet";
      last = drive.newest ? timeAgo(drive.newest.modified) : "—";
      lastNote = drive.newest ? drive.newest.name : "No files yet";
    }
    return [
      { label: "Total files", value: files, note: filesNote },
      { label: "Storage used", value: size, note: sizeNote },
      { label: "Largest file", value: largest, note: largestNote },
      { label: "Last upload", value: last, note: lastNote },
      { label: "Rejected submissions", value: rejected, note: "from all agencies" },
    ];
  }

  if (myRole === "data_owner") {
    const s = dashboardInfo && dashboardInfo.submissions;
    const show = key => (s ? s[key] : "…");
    return [
      { label: "Submitted files", value: show("submitted"), note: "by Data Stewards of your agency" },
      { label: "Returned for edit", value: show("returned"), note: "times a file was returned for revision" },
      { label: "Rejected submissions", value: show("rejected"), note: "final decisions" },
      { label: "Pending resubmission", value: show("awaitingResubmission"), note: "returned, waiting for a revised file" },
    ];
  }

  // Everyone else: the files in their agency folder (top level)
  const totalSize = rootFiles.reduce((sum, f) => sum + f.size, 0);
  const largest = rootFiles.reduce((best, f) => (!best || f.size > best.size ? f : best), null);
  const newest = rootFiles.reduce((best, f) => (!best || f.modified > best.modified ? f : best), null);
  return [
    { label: "Files", value: rootFiles.length, note: "in the shared drive (top level)" },
    { label: "Storage used", value: formatSize(totalSize), note: "across those files" },
    { label: "Largest file", value: largest ? formatSize(largest.size) : "—", note: largest ? largest.name : "No files yet" },
    { label: "Last upload", value: newest ? timeAgo(newest.modified) : "—", note: newest ? newest.name : "No files yet" },
  ];
}

function renderStatCards() {
  const cards = statCards();
  for (const grid of document.querySelectorAll("[data-stat-grid]")) {
    grid.innerHTML = "";
    for (const card of cards) {
      const box = document.createElement("div");
      box.className = "card stat";
      const label = document.createElement("div");
      label.className = "stat-label";
      label.textContent = card.label;
      const value = document.createElement("div");
      value.className = "stat-value";
      value.textContent = card.value;
      const note = document.createElement("div");
      note.className = "stat-note ellipsis";
      note.textContent = card.note || "";
      note.title = card.note || "";
      box.append(label, value, note);
      grid.append(box);
    }
  }
}

async function loadDashboardStats() {
  if (myRole !== "admin" && myRole !== "data_owner") return;
  try {
    const response = await api("/api/dashboard");
    const data = await response.json();
    if (response.ok) dashboardInfo = data;
  } catch { }
  renderStatCards();
}

function renderDashboard() {
  renderStatCards();

  // "File types" bars
  const bars = document.getElementById("type-bars");
  bars.innerHTML = "";
  if (rootFiles.length === 0) {
    bars.innerHTML = '<p class="empty-note">No files to summarise yet.</p>';
  } else {
    const counts = {};
    for (const file of rootFiles) {
      const group = groupOf(file.name);
      counts[group] = (counts[group] || 0) + 1;
    }
    const mostCommon = Math.max(...Object.values(counts));
    for (const group of Object.keys(counts).sort((a, b) => counts[b] - counts[a])) {
      const row = document.createElement("div");
      row.className = "bar-row";

      const label = document.createElement("span");
      label.className = "bar-label";
      label.textContent = GROUP_ICONS[group] + " " + group;

      const track = document.createElement("div");
      track.className = "bar-track";
      const fill = document.createElement("div");
      fill.className = "bar-fill";
      fill.style.width = (counts[group] / mostCommon) * 100 + "%";
      track.append(fill);

      const count = document.createElement("span");
      count.className = "bar-count";
      count.textContent = counts[group];

      row.append(label, track, count);
      bars.append(row);
    }
  }

  // "Recent uploads" list: the 5 newest files
  const recent = document.getElementById("recent-list");
  recent.innerHTML = "";
  if (rootFiles.length === 0) {
    recent.innerHTML = '<li class="empty-note">Nothing in the drive yet.</li>';
  }
  const newestFirst = [...rootFiles].sort((a, b) => b.modified - a.modified).slice(0, 5);
  for (const file of newestFirst) {
    const li = document.createElement("li");
    const link = document.createElement("a");
    link.textContent = file.name;
    link.href = file.link;
    link.target = "_blank";
    link.rel = "noopener";
    const when = document.createElement("span");
    when.className = "when";
    when.textContent = timeAgo(file.modified);
    li.append(link, when);
    recent.append(li);
  }
}

// ---------- File list (read from the shared PSA drive) ----------

function matchesSearch(item) {
  return item.name.toLowerCase().includes(searchBox.value.trim().toLowerCase());
}

function renderBreadcrumb() {
  breadcrumb.innerHTML = "";
  breadcrumb.hidden = !currentPath;
  if (!currentPath) return;

  const home = document.createElement("button");
  home.type = "button";
  home.className = "crumb";
  home.textContent = "All files";
  home.onclick = () => loadFiles("");
  breadcrumb.append(home);

  const parts = currentPath.split("/");
  parts.forEach((part, index) => {
    const separator = document.createElement("span");
    separator.className = "crumb-sep";
    separator.textContent = "/";
    breadcrumb.append(separator);

    if (index === parts.length - 1) {
      const here = document.createElement("span");
      here.className = "crumb-here";
      here.textContent = part;
      breadcrumb.append(here);
    } else {
      const crumb = document.createElement("button");
      crumb.type = "button";
      crumb.className = "crumb";
      crumb.textContent = part;
      const target = parts.slice(0, index + 1).join("/");
      crumb.onclick = () => loadFiles(target);
      breadcrumb.append(crumb);
    }
  });
}

function renderFileList() {
  const sort = sortBox.value;
  const folders = listing.folders.filter(matchesSearch).sort((a, b) => a.name.localeCompare(b.name));
  const files = listing.files.filter(matchesSearch);

  if (sort === "name") files.sort((a, b) => a.name.localeCompare(b.name));
  if (sort === "size") files.sort((a, b) => b.size - a.size);
  if (sort === "new") files.sort((a, b) => b.modified - a.modified);

  renderBreadcrumb();
  fileList.innerHTML = "";

  // Folders first: click one to go inside it
  for (const folder of folders) {
    const li = document.createElement("li");
    li.className = "file";

    const icon = document.createElement("span");
    icon.className = "icon";
    icon.textContent = "📂";

    const info = document.createElement("div");
    info.className = "info";
    const open = document.createElement("button");
    open.type = "button";
    open.className = "name folder-name";
    open.textContent = folder.name;
    open.title = folder.name;
    open.onclick = () => loadFiles(folder.path);
    const meta = document.createElement("span");
    meta.className = "meta";
    meta.textContent = "Folder" + (folder.modified ? " · " + new Date(folder.modified * 1000).toLocaleString() : "");
    info.append(open, meta);

    li.append(icon, info);
    fileList.append(li);
  }

  for (const file of files) {
    const li = document.createElement("li");
    li.className = "file";

    // textContent (not innerHTML) keeps odd file names from running as code
    const icon = document.createElement("span");
    icon.className = "icon";
    icon.textContent = GROUP_ICONS[groupOf(file.name)];

    const info = document.createElement("div");
    info.className = "info";

    const link = document.createElement("a");
    link.className = "name";
    link.textContent = file.name;
    link.href = file.link;               // shows the file in the drive (needs the VPN)
    link.target = "_blank";
    link.rel = "noopener";
    link.title = file.name;

    const meta = document.createElement("span");
    meta.className = "meta";
    meta.textContent = formatSize(file.size) +
      (file.modified ? " · " + new Date(file.modified * 1000).toLocaleString() : "");

    info.append(link, meta);

    const download = document.createElement("a");
    download.className = "button";
    download.textContent = "Download";
    download.href = file.download;
    download.rel = "noopener";

    li.append(icon, info, download);
    fileList.append(li);
  }

  const total = listing.folders.length + listing.files.length;
  const shown = folders.length + files.length;
  countEl.textContent = total ? "(" + total + ")" : "";
  emptyMsg.hidden = shown > 0 || !filesError.hidden || !connectCard.hidden;
  emptyMsg.textContent = total
    ? "Nothing matches your search."
    : "This folder is empty. Use “Upload files” to add files to the drive.";
}

// Loads one folder of the drive ("" = the top). refresh=true skips the server's short-term memory.
async function loadFiles(path = currentPath, refresh = false) {
  const query = new URLSearchParams();
  if (path) query.set("path", path);
  if (refresh) query.set("refresh", "1");
  searchBox.value = path === currentPath ? searchBox.value : "";
  filesError.hidden = true;
  connectCard.hidden = true;

  let data = {};
  let ok = false;
  try {
    const response = await api("/api/files" + (query.toString() ? "?" + query : ""));
    try { data = await response.json(); } catch { }
    ok = response.ok;
    if (!ok && !data.error) data.error = "The file list could not be loaded.";
  } catch (error) {
    if (error.message === "Not logged in") return;
    data = { error: "Could not reach the CLDHIS server." };
  }

  if (ok && data.needsConnect) {
    // The drive asks for an OTP, so the person signs in on the drive's own page first
    document.getElementById("connect-message").textContent = data.message || "Connect your PSA drive account to see the files.";
    connectCard.hidden = false;
    currentPath = "";
    listing = { path: "", folders: [], files: [] };
    rootFiles = [];
  } else if (ok) {
    currentPath = data.path || "";
    listing = { path: currentPath, folders: data.folders || [], files: data.files || [] };
    if (!currentPath) rootFiles = listing.files;
  } else {
    filesError.textContent = data.error;
    filesError.hidden = false;
    currentPath = path;
    listing = { path, folders: [], files: [] };
    if (!path) rootFiles = [];
  }
  renderFileList();
  renderDashboard();
}

// ---------- Connect to the PSA drive (sign in with OTP on the drive's own page) ----------

connectButton.onclick = async () => {
  // Open the tab right now (browsers block pop-ups that open after a wait), fill it in below
  const tab = window.open("about:blank", "_blank");
  connectButton.disabled = true;
  showFeedback(connectStatus, "Opening the drive sign-in page...", true);

  const result = await sendJson("/api/drive/connect", {});
  if (!result.ok) {
    if (tab) tab.close();
    showFeedback(connectStatus, result.data.error || "Could not start the sign-in.", false);
    connectButton.disabled = false;
    return;
  }
  const loginUrl = result.data.loginUrl;
  if (tab) tab.location.href = loginUrl;

  showFeedback(connectStatus, "Sign in on the drive page and approve access. Waiting for you... ", true);
  const again = document.createElement("a");
  again.href = loginUrl;
  again.target = "_blank";
  again.rel = "noopener";
  again.textContent = "Open the sign-in page";
  connectStatus.append(again);

  clearInterval(connectTimer);
  let tries = 0;
  connectTimer = setInterval(async () => {
    tries += 1;
    const poll = await sendJson("/api/drive/poll", {});
    if (poll.ok && poll.data.connected) {
      clearInterval(connectTimer);
      connectButton.disabled = false;
      await loadFiles(currentPath, true);
      loadDashboardStats();                                // the administrator's totals need the drive connection
    } else if (!poll.ok || tries > 100) {         // about 5 minutes
      clearInterval(connectTimer);
      showFeedback(connectStatus, poll.data.error || "The sign-in was not completed. Press the button to try again.", false);
      connectButton.disabled = false;
    }
  }, 3000);
};

// ---------- Account requests (administrators only) ----------

const adminFeedback = document.getElementById("admin-feedback");

function textCell(text) {
  const td = document.createElement("td");
  td.textContent = text || "—";
  return td;
}

function statusPill(status) {
  const pill = document.createElement("span");
  pill.className = "pill " + status;
  pill.textContent = status[0].toUpperCase() + status.slice(1);
  return pill;
}

function reviewButton(username, action, label, className) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  if (className) button.className = className;
  button.onclick = () => reviewAccount(username, action);
  return button;
}

function renderAccounts(accounts) {
  const pending = accounts.filter(a => a.status === "pending");

  const badge = document.getElementById("pending-badge");
  badge.textContent = pending.length;
  badge.hidden = pending.length === 0;
  document.getElementById("pending-count").textContent = pending.length ? "(" + pending.length + ")" : "";

  // Waiting for approval: big cards with Approve / Decline
  const pendingList = document.getElementById("pending-list");
  pendingList.innerHTML = "";
  if (pending.length === 0) {
    pendingList.innerHTML = '<p class="empty-note">No one is waiting for approval.</p>';
  }
  for (const account of pending) {
    const card = document.createElement("div");
    card.className = "account-card";

    const info = document.createElement("div");
    info.className = "account-info";
    const name = document.createElement("strong");
    name.textContent = [account.first_name, account.last_name].filter(Boolean).join(" ") || account.username;
    const line1 = document.createElement("span");
    line1.textContent = [account.position, account.agency].filter(Boolean).join(", ") +
      " · wants to be: " + (ROLE_LABELS[account.role] || account.role);
    const line2 = document.createElement("span");
    line2.className = "muted small";
    line2.textContent = [account.email, account.phone, account.username.includes("@") ? "" : "@" + account.username].filter(Boolean).join(" · ");
    info.append(name, line1, line2);

    const actions = document.createElement("div");
    actions.className = "account-actions";
    actions.append(reviewButton(account.username, "approve", "Approve", "primary"),
      reviewButton(account.username, "decline", "Decline", "delete"));
    card.append(info, actions);
    pendingList.append(card);
  }

  // Everyone
  const body = document.getElementById("accounts-body");
  body.innerHTML = "";
  const order = { pending: 0, approved: 1, declined: 2 };
  const everyone = [...accounts].sort((a, b) =>
    order[a.status] - order[b.status] || a.username.localeCompare(b.username));
  for (const account of everyone) {
    const row = document.createElement("tr");
    const name = [account.first_name, account.last_name].filter(Boolean).join(" ") || account.username;
    const contact = [account.email, account.phone].filter(Boolean).join(" · ");
    const status = document.createElement("td");
    status.append(statusPill(account.status));
    if (account.role === "admin") {
      const tag = document.createElement("span");
      tag.className = "pill admin";
      tag.textContent = "Admin";
      status.append(" ", tag);
    }
    const actions = document.createElement("td");
    actions.className = "row-actions";
    const edit = document.createElement("button");
    edit.type = "button";
    edit.textContent = "Edit";
    edit.onclick = () => openAccountEditor(account);
    actions.append(edit);
    if (!(account.role === "admin" && account.status === "approved")) {
      if (account.status !== "approved") actions.append(reviewButton(account.username, "approve", "Approve"));
      if (account.status !== "declined") actions.append(reviewButton(account.username, "decline", "Decline", "delete"));
    }
    row.append(textCell(name), textCell(account.agency), textCell(account.position),
      textCell(ROLE_LABELS[account.role] || account.role), textCell(contact), status, actions);
    body.append(row);
  }
}

async function loadAccounts() {
  try {
    const response = await api("/api/admin/accounts");
    const data = await response.json();
    if (!response.ok) {
      showFeedback(adminFeedback, data.error || "Could not load the accounts.", false);
      return;
    }
    adminFeedback.hidden = true;
    renderAccounts(data.accounts);
  } catch (error) {
    if (error.message !== "Not logged in") {
      showFeedback(adminFeedback, "Could not reach the server.", false);
    }
  }
}

async function reviewAccount(username, action) {
  const result = await sendJson("/api/admin/review", { username, action });
  if (result.ok) {
    const person = result.data.account;
    showFeedback(adminFeedback,
      (action === "approve" ? "Approved " : "Declined ") + person.username + ".", true);
    await loadAccounts();
  } else {
    showFeedback(adminFeedback, result.data.error || "That did not work.", false);
  }
}

document.getElementById("refresh-accounts").onclick = loadAccounts;

// ----- Edit someone's profile -----

const editForm = document.getElementById("edit-account");
const editFeedback = document.getElementById("edit-feedback");
let editing = "";                      // the login name of the account being edited

function openAccountEditor(account) {
  editing = account.username;
  document.getElementById("edit-login").textContent = "(" + account.username + ")";
  document.getElementById("edit-first").value = account.first_name;
  document.getElementById("edit-last").value = account.last_name;
  document.getElementById("edit-email").value = account.email;
  document.getElementById("edit-phone").value = account.phone;
  document.getElementById("edit-position").value = account.position;
  document.getElementById("edit-password").value = "";

  const agency = document.getElementById("edit-agency");
  const names = agencyNames.slice();
  if (names.length === 0 || (account.agency && !names.some(n => n.toLowerCase() === account.agency.toLowerCase()))) {
    names.unshift(account.agency || "");          // an old free-text agency: shown, but must be changed to a listed one to save
  }
  agency.innerHTML = "";
  for (const name of names) {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name || "Select the agency";
    agency.append(option);
  }
  agency.value = names.find(n => n.toLowerCase() === (account.agency || "").toLowerCase()) || names[0];

  const role = document.getElementById("edit-role");
  role.value = account.role;
  role.disabled = account.username === myUsername;     // you can't change your own role
  editFeedback.hidden = true;
  editForm.hidden = false;
  editForm.scrollIntoView({ behavior: "smooth", block: "nearest" });
  document.getElementById("edit-first").focus();
}

function closeAccountEditor() {
  editForm.hidden = true;
  editing = "";
}

editForm.onsubmit = async event => {
  event.preventDefault();
  const button = document.getElementById("edit-save");
  button.disabled = true;
  const result = await sendJson("/api/admin/accounts/update", {
    username: editing,
    first_name: document.getElementById("edit-first").value,
    last_name: document.getElementById("edit-last").value,
    email: document.getElementById("edit-email").value,
    phone: document.getElementById("edit-phone").value,
    agency: document.getElementById("edit-agency").value,
    position: document.getElementById("edit-position").value,
    password: document.getElementById("edit-password").value,
    role: document.getElementById("edit-role").value,
  });
  button.disabled = false;
  if (result.ok) {
    closeAccountEditor();
    await loadAccounts();
    showFeedback(adminFeedback, "Saved the profile of " + result.data.account.username + "." +
      (result.data.passwordChanged ? " The new password is set; they were logged out, so tell them the new password." : ""), true);
  } else {
    showFeedback(editFeedback, result.data.error || "That did not work.", false);
  }
};
document.getElementById("edit-cancel").onclick = closeAccountEditor;

// ---------- Messages from "Contact us" (administrators only) ----------

const messagesFeedback = document.getElementById("messages-feedback");

let allMessages = [];
const messagesSearch = document.getElementById("messages-search");

function renderMessages(messages) {
  allMessages = messages;
  showMessages();
}

// Shows the messages that match the search box (all of them when it is empty)
function showMessages() {
  const words = messagesSearch.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const messages = allMessages.filter(item => {
    const text = [item.subject, item.name, item.email, item.username, item.date, item.message]
      .join(" ").toLowerCase();
    return words.every(word => text.includes(word));
  });

  const list = document.getElementById("messages-list");
  list.innerHTML = "";
  document.getElementById("messages-count").textContent = allMessages.length
    ? "(" + (words.length ? messages.length + " of " + allMessages.length : allMessages.length) + ")"
    : "";
  if (messages.length === 0) {
    list.innerHTML = '<p class="empty-note">' +
      (allMessages.length ? "No messages match your search." : "No messages yet.") + "</p>";
    return;
  }
  for (const item of messages) {
    const card = document.createElement("div");
    card.className = "message-card";

    const head = document.createElement("div");
    head.className = "msg-head";
    const subject = document.createElement("strong");
    subject.textContent = item.subject || "(no subject)";
    const date = document.createElement("span");
    date.className = "muted small";
    date.textContent = item.date;
    head.append(subject, date);

    const from = document.createElement("div");
    from.className = "muted small";
    from.textContent = [item.name, item.email, item.username && "(" + item.username + ")"].filter(Boolean).join(" ");

    const body = document.createElement("p");
    body.className = "msg-body";
    body.textContent = item.message;

    card.append(head, from, body);
    const actions = document.createElement("div");
    actions.className = "msg-actions";
    card.append(actions);
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "delete";
    remove.textContent = "Delete";
    remove.onclick = () => moveMessage("/api/admin/messages/delete", item, messagesFeedback,
      "Moved to Trash.", loadMessages);
    if (item.email) {
      const reply = document.createElement("a");
      reply.className = "button";
      // Opens a new Gmail message in a browser tab (instead of the computer's default mail program)
      reply.href = "https://mail.google.com/mail/?view=cm&fs=1&to=" + encodeURIComponent(item.email) +
        "&su=" + encodeURIComponent("Re: " + item.subject);
      reply.target = "_blank";
      reply.rel = "noopener";
      reply.textContent = "Reply via Gmail";
      actions.append(reply);
    }
    actions.append(remove);
    list.append(card);
  }
}

async function loadMessages() {
  try {
    const response = await api("/api/admin/messages");
    const data = await response.json();
    if (!response.ok) {
      showFeedback(messagesFeedback, data.error || "Could not load the messages.", false);
      return;
    }
    messagesFeedback.hidden = true;
    renderMessages(data.messages);
    await markMessagesRead();               // opening the page counts as reading them
  } catch (error) {
    if (error.message !== "Not logged in") {
      showFeedback(messagesFeedback, "Could not reach the server.", false);
    }
  }
}

// Delete / Restore / Delete forever all work the same way: tell the server which message, then reload
async function moveMessage(url, item, feedback, doneText, reload) {
  const result = await sendJson(url, { id: item.id, key: item.key });
  if (result.ok) {
    await reload();
    showFeedback(feedback, doneText, true);
  } else {
    showFeedback(feedback, result.data.error || "That did not work.", false);
    await reload();
  }
}

// ---------- Trash (administrators only) ----------

const trashFeedback = document.getElementById("trash-feedback");

function renderTrash(messages) {
  const list = document.getElementById("trash-list");
  list.innerHTML = "";
  document.getElementById("trash-count").textContent = messages.length ? "(" + messages.length + ")" : "";
  if (messages.length === 0) {
    list.innerHTML = '<p class="empty-note">The trash is empty.</p>';
    return;
  }
  for (const item of messages) {
    const card = document.createElement("div");
    card.className = "message-card";

    const head = document.createElement("div");
    head.className = "msg-head";
    const subject = document.createElement("strong");
    subject.textContent = item.subject || "(no subject)";
    const date = document.createElement("span");
    date.className = "muted small";
    date.textContent = item.date;
    head.append(subject, date);

    const from = document.createElement("div");
    from.className = "muted small";
    from.textContent = [item.name, item.email].filter(Boolean).join(" ") +
      (item.deleted_on ? " · deleted " + item.deleted_on : "") +
      (item.deleted_by ? " by " + item.deleted_by : "");

    const body = document.createElement("p");
    body.className = "msg-body";
    body.textContent = item.message;

    const actions = document.createElement("div");
    actions.className = "msg-actions";
    const restore = document.createElement("button");
    restore.type = "button";
    restore.textContent = "Restore";
    restore.onclick = () => moveMessage("/api/admin/trash/restore", item, trashFeedback,
      "Restored to Messages.", loadTrash);
    const purge = document.createElement("button");
    purge.type = "button";
    purge.className = "delete";
    purge.textContent = "Delete forever";
    purge.onclick = () => {
      if (confirm("Delete this message forever? This cannot be undone.")) {
        moveMessage("/api/admin/trash/purge", item, trashFeedback, "Deleted forever.", loadTrash);
      }
    };
    actions.append(restore, purge);

    card.append(head, from, body, actions);
    list.append(card);
  }
}

async function loadTrash() {
  try {
    const response = await api("/api/admin/trash");
    const data = await response.json();
    if (!response.ok) {
      showFeedback(trashFeedback, data.error || "Could not load the trash.", false);
      return;
    }
    renderTrash(data.messages);
  } catch (error) {
    if (error.message !== "Not logged in") {
      showFeedback(trashFeedback, "Could not reach the server.", false);
    }
  }
}

document.getElementById("refresh-trash").onclick = loadTrash;
document.getElementById("refresh-messages").onclick = loadMessages;
document.getElementById("messages-search-button").onclick = showMessages;
messagesSearch.oninput = showMessages;
messagesSearch.onkeydown = event => { if (event.key === "Enter") showMessages(); };
document.getElementById("messages-search-clear").onclick = () => {
  messagesSearch.value = "";
  showMessages();
  messagesSearch.focus();
};

// The banner and the red number on the sidebar item show how many messages are new
const messageBanner = document.getElementById("message-banner");
let lastUnread = 0;
let bannerDismissedAt = 0;      // closing the banner hides it until even more messages arrive

function showMessageNotice(unread) {
  lastUnread = unread;
  const badge = document.getElementById("messages-badge");
  badge.textContent = unread;
  badge.hidden = unread === 0;
  document.getElementById("banner-count").textContent = unread === 1 ? "1 new message" : unread + " new messages";
  if (unread === 0) bannerDismissedAt = 0;
  messageBanner.hidden = unread <= bannerDismissedAt;
}

async function checkMessages() {
  if (!isAdmin) return;
  try {
    const response = await api("/api/admin/messages-status");
    const data = await response.json();
    if (response.ok) showMessageNotice(data.unread);
  } catch { }                    // a failed check is just tried again a minute later
}

async function markMessagesRead() {
  await sendJson("/api/admin/messages/read", {});
  await checkMessages();
}

document.getElementById("banner-close").onclick = () => {
  bannerDismissedAt = lastUnread;
  messageBanner.hidden = true;
};

// ---------- File approval: Data Stewards submit, Data Owners decide ----------

const SUBMISSION_LABELS = {
  pending: "Waiting for review", approved: "Approved",
  returned: "Returned for revision", rejected: "Rejected"
};
const submissionsFeedback = document.getElementById("submissions-feedback");
const reviewFeedback = document.getElementById("review-feedback");
let reviewItems = [];

function submissionPill(status) {
  const pill = document.createElement("span");
  pill.className = "pill " + status;
  pill.textContent = SUBMISSION_LABELS[status] || status;
  return pill;
}

function submissionLine(item) {
  return formatSize(item.size) + " · submitted " + item.submitted_on +
    (Number(item.revision) > 1 ? " · revision " + item.revision : "");
}

function fileLink(item, text) {
  const link = document.createElement("a");
  link.href = "/api/submissions/" + item.id + "/file";
  link.textContent = text;
  return link;
}

function submissionHead(item) {
  const head = document.createElement("div");
  head.className = "msg-head";
  const name = document.createElement("strong");
  name.textContent = item.file_name;
  head.append(name, submissionPill(item.status));
  return head;
}

function commentNote(label, text) {
  const note = document.createElement("div");
  note.className = "comment-note";
  note.textContent = label + ": " + text;
  return note;
}

// ----- Data Steward: send a file, follow its progress, send a corrected file -----

async function sendSubmission(file, resubmitId) {
  if (file.size === 0) {
    showFeedback(submissionsFeedback, "That file is empty.", false);
    return;
  }
  if (file.size > maxUploadMb * 1024 * 1024) {
    showFeedback(submissionsFeedback, "That file is too big (up to " + maxUploadMb + " MB).", false);
    return;
  }
  showFeedback(submissionsFeedback, "Sending " + file.name + "...", true);
  let data = {};
  let ok = false;
  try {
    const response = await api("/api/submissions?name=" + encodeURIComponent(file.name) +
      (resubmitId ? "&resubmit=" + resubmitId : ""), {
      method: "PUT",
      headers: { "Content-Type": "application/octet-stream" },
      body: file,
    });
    try { data = await response.json(); } catch { }
    ok = response.ok;
  } catch (error) {
    if (error.message === "Not logged in") return;
    data = { error: "Could not reach the server." };
  }
  if (ok) {
    await loadSubmissions();
    showFeedback(submissionsFeedback, "Sent. A Data Owner of your agency will review it.", true);
  } else {
    showFeedback(submissionsFeedback, data.error || "The file could not be sent.", false);
  }
}

function renderSubmissions(items) {
  const returned = items.filter(i => i.status === "returned").length;
  const badge = document.getElementById("submissions-badge");
  badge.textContent = returned;
  badge.hidden = returned === 0;

  const list = document.getElementById("submissions-list");
  list.innerHTML = "";
  if (items.length === 0) {
    list.innerHTML = '<p class="empty-note">You haven\'t submitted any files yet.</p>';
    return;
  }
  for (const item of items) {
    const card = document.createElement("div");
    card.className = "message-card";
    const line = document.createElement("div");
    line.className = "muted small";
    line.textContent = submissionLine(item);
    card.append(submissionHead(item), line);

    if (item.status === "approved") {
      const done = document.createElement("div");
      done.className = "muted small";
      done.textContent = "Published to the drive as " + (item.published_as || item.file_name) +
        (item.reviewed_on ? " on " + item.reviewed_on : "") + ".";
      card.append(done);
    }
    if (item.comment && (item.status === "returned" || item.status === "rejected")) {
      card.append(commentNote("Data Owner's comment", item.comment));
    }

    const actions = document.createElement("div");
    actions.className = "msg-actions";
    actions.append(fileLink(item, "Download my file"));
    if (item.status === "returned") {
      const revise = document.createElement("button");
      revise.type = "button";
      revise.className = "primary";
      revise.textContent = "Upload a revised file";
      revise.onclick = () => {
        const picker = document.createElement("input");
        picker.type = "file";
        picker.onchange = () => { if (picker.files[0]) sendSubmission(picker.files[0], item.id); };
        picker.click();
      };
      actions.append(revise);
    }
    card.append(actions);
    list.append(card);
  }
}

async function loadSubmissions() {
  try {
    const response = await api("/api/submissions");
    const data = await response.json();
    if (response.ok) renderSubmissions(data.submissions);
  } catch { }
}

const submitFile = document.getElementById("submit-file");
document.getElementById("submit-pick").onclick = () => submitFile.click();
submitFile.onchange = async () => {
  if (submitFile.files[0]) await sendSubmission(submitFile.files[0], "");
  submitFile.value = "";
};
document.getElementById("refresh-submissions").onclick = loadSubmissions;

// ----- Data Owner (or administrator): look at a file, then approve / return / reject -----

async function decide(item, action, comment) {
  if (action === "approve" &&
    !confirm("Approve \"" + item.file_name + "\" and publish it to the " + item.agency + " folder in the PSA drive?")) {
    return;
  }
  if (action !== "approve" && !comment.trim()) {
    showFeedback(reviewFeedback, "Please write a comment so the Data Steward knows why.", false);
    return;
  }
  showFeedback(reviewFeedback, action === "approve" ? "Publishing to the drive..." : "Saving...", true);
  const result = await sendJson("/api/submissions/review", { id: item.id, action, comment });
  await loadReview();
  loadDashboardStats();
  if (result.ok) {
    const done = result.data.submission;
    showFeedback(reviewFeedback, action === "approve"
      ? "Approved and published to the drive as " + done.published_as + "."
      : action === "return" ? "Returned to the Data Steward for revision." : "Rejected.", true);
    const warn = result.data.datasetWarning ? " (" + result.data.datasetWarning + ")" : "";
    showFeedback(reviewFeedback, action === "approve"
      ? "Approved and published to the drive as " + done.published_as + "." + warn
      : action === "return" ? "Returned to the Data Steward for revision." : "Rejected.", !result.data.datasetWarning);

  } else {
    showFeedback(reviewFeedback, result.data.error || "That did not work.", false);
  }
}

function renderReview() {
  const showAll = document.getElementById("review-filter").value === "all";
  const waiting = reviewItems.filter(i => i.status === "pending").length;
  const badge = document.getElementById("review-badge");
  badge.textContent = waiting;
  badge.hidden = waiting === 0;
  document.getElementById("review-count").textContent = waiting ? "(" + waiting + " waiting)" : "";

  const items = showAll ? reviewItems : reviewItems.filter(i => i.status === "pending");
  const list = document.getElementById("review-list");
  list.innerHTML = "";
  if (items.length === 0) {
    list.innerHTML = '<p class="empty-note">' +
      (showAll ? "No files have been submitted yet." : "No files are waiting for your review.") + "</p>";
    return;
  }
  for (const item of items) {
    const card = document.createElement("div");
    card.className = "message-card";

    const from = document.createElement("div");
    from.className = "muted small";
    from.textContent = [item.steward_name, item.position, item.agency, item.steward_email].filter(Boolean).join(" · ");
    const line = document.createElement("div");
    line.className = "muted small";
    line.textContent = submissionLine(item);
    card.append(submissionHead(item), from, line);

    if (item.status === "pending") {
      if (item.comment) card.append(commentNote("Your earlier comment", item.comment));
      const comment = document.createElement("textarea");
      comment.rows = 2;
      comment.maxLength = 1000;
      comment.placeholder = "Comment (required to return for revision or to reject)";
      const actions = document.createElement("div");
      actions.className = "msg-actions";
      const approve = document.createElement("button");
      approve.type = "button";
      approve.className = "primary";
      approve.textContent = "Approve";
      approve.onclick = () => decide(item, "approve", comment.value);
      const giveBack = document.createElement("button");
      giveBack.type = "button";
      giveBack.textContent = "Return for revision";
      giveBack.onclick = () => decide(item, "return", comment.value);
      const reject = document.createElement("button");
      reject.type = "button";
      reject.className = "delete";
      reject.textContent = "Reject";
      reject.onclick = () => decide(item, "reject", comment.value);
      if (/\.(csv|xlsx|px)$/i.test(item.file_name) && window.previewSubmissionChart) {
        const preview = document.createElement("button");
        preview.type = "button";
        preview.textContent = "Preview chart";
        preview.onclick = () => window.previewSubmissionChart(item);
        actions.append(preview);
      }
      actions.append(fileLink(item, "Download to check the file"), approve, giveBack, reject);
      card.append(comment, actions);
    } else {
      const who = document.createElement("div");
      who.className = "muted small";
      who.textContent = (SUBMISSION_LABELS[item.status] || item.status) + " by " + (item.reviewer || "—") +
        (item.reviewed_on ? " on " + item.reviewed_on : "") +
        (item.status === "approved" && item.published_as ? " · published as " + item.published_as : "");
      card.append(who);
      if (item.comment) card.append(commentNote("Comment", item.comment));
      const actions = document.createElement("div");
      actions.className = "msg-actions";
      actions.append(fileLink(item, "Download file"));
      card.append(actions);
    }
    list.append(card);
  }
}

async function loadReview() {
  try {
    const response = await api("/api/submissions?view=review");
    const data = await response.json();
    if (response.ok) {
      reviewItems = data.submissions;
      renderReview();
    }
  } catch { }
}

document.getElementById("review-filter").onchange = renderReview;
document.getElementById("refresh-review").onclick = loadReview;

// ---------- Contact form ----------

const contactForm = document.getElementById("contact-form");
const contactFeedback = document.getElementById("contact-feedback");

contactForm.onsubmit = async event => {
  event.preventDefault();
  contactFeedback.hidden = true;
  const button = document.getElementById("contact-button");
  button.disabled = true;

  const result = await sendJson("/api/contact", {
    subject: contactForm.subject.value,
    message: contactForm.message.value,
  });

  if (result.ok) {
    showFeedback(contactFeedback, "Thank you! Your message has been sent.", true);
    contactForm.reset();
  } else {
    showFeedback(contactFeedback, result.data.error || "Could not send your message.", false);
  }
  button.disabled = false;
};

// ---------- Change password ----------

const passwordForm = document.getElementById("password-form");
const passwordFeedback = document.getElementById("password-feedback");

passwordForm.onsubmit = async event => {
  event.preventDefault();
  passwordFeedback.hidden = true;

  if (passwordForm.new.value !== passwordForm.confirm.value) {
    showFeedback(passwordFeedback, "The two new passwords don't match.", false);
    return;
  }

  const button = document.getElementById("password-button");
  button.disabled = true;
  const result = await sendJson("/api/password", {
    current_password: passwordForm.current.value,
    new_password: passwordForm.new.value,
  });

  if (result.ok) {
    showFeedback(passwordFeedback, "Your password has been changed.", true);
    passwordForm.reset();
  } else {
    showFeedback(passwordFeedback, result.data.error || "Could not change the password.", false);
  }
  button.disabled = false;
};

// ---------- Wire everything up ----------

// Every "Upload files" / "Open the drive" link goes to the PSA drive (its address is set in showAccount).
// Until we know it, don't let the click change the page.
for (const link of document.querySelectorAll(".js-drive")) {
  link.addEventListener("click", event => {
    closeMenu();
    if (!driveUrl) event.preventDefault();
  });
}

// Log out
document.getElementById("logout-button").onclick = async () => {
  await fetch("/api/logout", { method: "POST" });
  location.href = "/login.html";
};

// Re-draw the list whenever the search or sort changes
searchBox.oninput = renderFileList;
sortBox.onchange = renderFileList;
document.getElementById("refresh-files").onclick = () => loadFiles(currentPath, true);

// Start: show the right page, find out who is logged in, load the files
showView();
fillDashboardSpaces("");
api("/api/me").then(r => r.json()).then(showAccount);
loadFiles();
