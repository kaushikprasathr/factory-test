// Examples for rules.yml. Never imported or run. `ruleid` marks a line that must be flagged; `ok` one that must not.
export function keep(token: string, box: HTMLElement) {
  // ruleid: login-in-browser-storage
  localStorage.setItem("access_token", token);
  // ruleid: login-in-browser-storage
  window.sessionStorage.setItem("jwt", token);
  // ok: login-in-browser-storage
  localStorage.setItem("theme", "dark");
  // ruleid: raw-html
  box.innerHTML = token;
  // ok: raw-html
  box.textContent = token;
}

// ruleid: message-without-origin
window.addEventListener("message", (event) => {
  console.log(event.data);
});
// ok: message-without-origin
window.addEventListener("message", (event) => {
  if (event.origin !== "https://example.com") return;
  console.log(event.data);
});
// ok: message-without-origin
window.addEventListener("message", (event) => {
  if (event.origin === "https://example.com") {
    console.log(event.data);
  }
});
