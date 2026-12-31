// SPDX-License-Identifier: Apache-2.0
// Runs the web client's welcome banner module with a small Odoo stub.
import fs from "node:fs";
import vm from "node:vm";

const input = JSON.parse(fs.readFileSync(0, "utf8"));
const source = fs.readFileSync(process.argv[2], "utf8")
  .replace(/^import .*;$/gm, "");

const storage = new Map(Object.entries(input.storage || {}));
let session = {};
let env;
let controller = null;
let client;
let navbar;

function load(login, uid = 2, db = "example_db") {
  session = {
    db,
    uid,
    erpforge_branded_home: input.branded ? { action_id: 90 } : undefined,
    erpforge_home_welcome: input.disabled ? undefined : {
      company_id: 1,
      text: "Welcome to your Example Company workspace",
      color: "#1e3a8a",
      login_id: login,
    },
  };
  class WebClient {
    setup() {
      this.actionService = { get currentController() { return controller; } };
      this.env = env;
    }
  }
  class NavBar {
    setup() {}
    _openAppMenuSidebar() {
      this.state.isAppMenuSidebarOpened = !this.state.isAppMenuSidebarOpened;
    }
    _closeAppMenuSidebar() { this.state.isAppMenuSidebarOpened = false; }
  }
  env = { bus: new EventTarget() };
  const window = {
    sessionStorage: {
      getItem(k) { if (input.noStorage) throw new Error("unavailable"); return storage.has(k) ? storage.get(k) : null; },
      setItem(k, v) { if (input.noStorage) throw new Error("unavailable"); storage.set(k, String(v)); },
    },
  };
  const context = vm.createContext({
    window, session, WebClient, NavBar,
    proxy: (o) => o,
    onWillDestroy: () => {},
    render: () => {},
    patch: (target, ext) => {
      Object.setPrototypeOf(
        ext, Object.create(Object.getPrototypeOf(target), Object.getOwnPropertyDescriptors(target))
      );
      // Use a subclass-like link for the two Navbar super calls below.
      for (const [key, desc] of Object.entries(Object.getOwnPropertyDescriptors(ext))) {
        Object.defineProperty(target, key, { ...desc, configurable: true });
      }
    },
    encodeURIComponent, JSON, String, Boolean, Object,
  });
  // Restore normal property definitions so super works through Object.assign.
  vm.runInContext(source, context);
  controller = null;
  client = new WebClient();
  client.setup();
  navbar = new NavBar();
  navbar.state = { isAppMenuSidebarOpened: false };
}

function go(type, id = 1, tag = undefined) {
  controller = {
    viewType: type,
    action: tag ? { tag } : { id, res_model: "res.partner" },
    props: type === "form" ? { type, resId: id } : { type },
    state: {},
  };
  env.bus.dispatchEvent(new Event("ACTION_MANAGER:UI-UPDATED"));
}

function snapshot() {
  return {
    page: client.entraFirstScreenWelcomeVisible,
    menu: navbar.entraHomeMenuWelcomeVisible && Boolean(client.entraHomeWelcomeState.menuOpen),
  };
}

const results = [];
for (const step of input.steps) {
  const [op, a, b, c] = step;
  if (op === "load") load(a, b, c);
  else if (op === "list") go("list", a ?? 1);
  else if (op === "form") go("form", a ?? 2);
  else if (op === "branded-home") go("client", 90, "erpforge_entra_sso.branded_home");
  else if (op === "home") go("client", 1, "menu");
  else if (op === "repeat") env.bus.dispatchEvent(new Event("ACTION_MANAGER:UI-UPDATED"));
  else if (op === "open") navbar.entraSetHomeMenuOpen(true);
  else if (op === "close") navbar.entraSetHomeMenuOpen(false);
  else if (op === "mobile-open") navbar._openAppMenuSidebar();
  else if (op === "mobile-close") navbar._closeAppMenuSidebar();
  else if (op === "dismiss") client.dismissEntraHomeWelcome();
  else if (op === "dismiss-menu") navbar.dismissEntraHomeWelcome();
  else throw new Error("Unknown step " + op);
  results.push(snapshot());
}
process.stdout.write(JSON.stringify({ results, storage: Object.fromEntries(storage) }));
