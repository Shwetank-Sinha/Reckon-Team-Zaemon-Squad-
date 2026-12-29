const admin = location.pathname.endsWith("/admin");
const $ = id => document.getElementById(id);
$("heading").textContent = admin ? "Supervisor sign-in" : "Employee sign-in";
$("intro").textContent = admin ? "Review employee chats and guardrail alerts." :
  "Chats are recorded for authorized review, even after you clear a conversation.";
$("switch").href = admin ? "/login/employee" : "/login/admin";
$("switch").textContent = admin ? "Employee sign-in" : "Supervisor sign-in";
const button = document.querySelector("button.primary");
$("reveal").onclick=()=>{
  const show=$("password").type==="password";
  $("password").type=show?"text":"password";
  $("reveal").setAttribute("aria-pressed",show);
  $("reveal").setAttribute("aria-label",show?"Hide password":"Show password");
};
let setup = false;
fetch("/auth/info").then(r => r.json()).then(info => {
  $("offline").hidden = !info.offline;
  if (info.demo_auth) {
    $("intro").textContent += " Local demo mode accepts any username and password.";
  }
  setup = admin && info.setup;
  if (setup) {
    $("heading").textContent = "Set up authority access";
    $("intro").textContent = "Choose your account name and a password of at least 12 characters. You can add employees after setup.";
    $("password").autocomplete = "new-password";
    $("password").minLength = 12;
    button.textContent = "Create supervisor account";
  } else if (info.setup) {
    $("intro").textContent = "Set up the supervisor account first, then add an employee from the dashboard.";
    $("switch").textContent = "Set up authority access";
  }
  button.disabled = false;
}).catch(() => { $("error").textContent = "Could not reach RECKON. Reload to retry."; });
document.querySelector("form").onsubmit = async e => {
  e.preventDefault();
  button.disabled = true;
  try {
    const options = {
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({name:$("name").value, password:$("password").value})
    };
    if (setup) {
      const result = await fetch("/auth/admin/create",options);
      if (!result.ok) {
        $("error").textContent = (await result.json()).detail;
        return;
      }
      setup = false;
    }
    const res = await fetch(admin ? "/auth/admin/login" : "/auth/employee/login", options);
    if (res.ok) location.replace(admin ? "/authority" : "/");
    else $("error").textContent = "Check your account name and password.";
  } catch {
    $("error").textContent = "Could not reach RECKON. Try again.";
  } finally { button.disabled = false; }
};
