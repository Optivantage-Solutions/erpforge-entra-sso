// SPDX-License-Identifier: Apache-2.0
import { onWillDestroy, proxy } from "@odoo/owl";
import { patch } from "@web/core/utils/patch";
import { render } from "@web/owl2/utils";
import { session } from "@web/session";
import { NavBar } from "@web/webclient/navbar/navbar";
import { WebClient } from "@web/webclient/webclient";

const COLOR = /^#[0-9a-fA-F]{6}$/;

const payload = session.erpforge_home_welcome;
const welcome = payload && typeof payload.text === "string" ? payload : null;
const storageKey = [
    "erpforge_entra_sso.home_welcome",
    encodeURIComponent(String(session.db ?? "")),
    encodeURIComponent(String(session.uid ?? "")),
].join(".");

function readState() {
    const initial = { dismissed: false, leftFirst: false, screen: "" };
    if (!welcome) {
        return initial;
    }
    try {
        const saved = JSON.parse(window.sessionStorage.getItem(storageKey) || "null");
        if (saved && saved.login === welcome.login_id) {
            return {
                dismissed: saved.dismissed === true,
                leftFirst: saved.leftFirst === true,
                screen: typeof saved.screen === "string" ? saved.screen : "",
            };
        }
    } catch {
        // Storage can be unavailable; keep the state for this page.
    }
    return initial;
}

const state = proxy({ ...readState(), menuOpen: false, homeScreen: false, ready: false });

function saveState() {
    if (!welcome) {
        return;
    }
    try {
        window.sessionStorage.setItem(
            storageKey,
            JSON.stringify({
                login: welcome.login_id,
                dismissed: state.dismissed,
                leftFirst: state.leftFirst,
                screen: state.screen,
            })
        );
    } catch {
        // The in-memory state still applies until the page is reloaded.
    }
}

function screenOf(controller) {
    const route = controller.state || {};
    const props = controller.props || {};
    const action = controller.action || {};
    return JSON.stringify([
        action.id || action.xml_id || action.path || action.tag || action.res_model || "",
        controller.viewType || props.type || "",
        props.resId || route.resId || "",
    ]);
}

function isHomeMenu(controller) {
    const tag = controller?.action?.tag;
    return (
        tag === "erpforge_entra_sso.branded_home" || tag === "menu" || tag === "home"
    );
}

const common = {
    get entraHomeWelcome() {
        return welcome;
    },

    get entraHomeWelcomeStyle() {
        const color = welcome?.color;
        return typeof color === "string" && COLOR.test(color)
            ? "--erpforge-welcome-color: " + color + ";"
            : "";
    },

    get entraHomeMenuWelcomeVisible() {
        // With the branded home enabled, the branded page is the only home screen.
        return Boolean(welcome && !state.dismissed && !session.erpforge_branded_home);
    },

    dismissEntraHomeWelcome() {
        state.dismissed = true;
        saveState();
    },
};

function extend(target, extension) {
    Object.defineProperties(extension, Object.getOwnPropertyDescriptors(common));
    patch(target, extension);
}

extend(WebClient.prototype, {
    setup() {
        super.setup();
        this.entraHomeWelcomeState = state;
        if (!welcome) {
            return;
        }
        let firstController = null;
        const update = () => {
            const controller = this.actionService.currentController;
            if (!controller) {
                return;
            }
            state.ready = true;
            state.homeScreen = isHomeMenu(controller);
            if (!state.leftFirst) {
                const screen = screenOf(controller);
                if (!firstController && !state.screen) {
                    firstController = controller;
                    state.screen = screen;
                    saveState();
                } else if (!firstController && state.screen === screen) {
                    firstController = controller;
                } else if (controller !== firstController) {
                    state.leftFirst = true;
                    saveState();
                }
            }
            render(this);
        };
        this.env.bus.addEventListener("ACTION_MANAGER:UI-UPDATED", update);
        onWillDestroy(() => {
            this.env.bus.removeEventListener("ACTION_MANAGER:UI-UPDATED", update);
        });
    },

    get entraFirstScreenWelcomeVisible() {
        return Boolean(
            welcome &&
            !state.dismissed &&
            !state.menuOpen &&
            ((state.ready && !state.leftFirst && state.screen) || state.homeScreen)
        );
    },
});

extend(NavBar.prototype, {
    entraSetHomeMenuOpen(open) {
        state.menuOpen = Boolean(open);
    },

    _openAppMenuSidebar() {
        const result = super._openAppMenuSidebar(...arguments);
        state.menuOpen = Boolean(this.state.isAppMenuSidebarOpened);
        return result;
    },

    _closeAppMenuSidebar() {
        const result = super._closeAppMenuSidebar(...arguments);
        state.menuOpen = false;
        return result;
    },
});
