// SPDX-License-Identifier: Apache-2.0
import { Component, onMounted, onWillStart, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { browser } from "@web/core/browser/browser";
import { router } from "@web/core/browser/router";
import { session } from "@web/session";
import { ActionPlugin, standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { NavBar } from "@web/webclient/navbar/navbar";

const home = session.erpforge_branded_home || null;
const COLOR = /^#[0-9a-fA-F]{6}$/;
const homeVisibility = { active: false };
const homeListeners = new Set();

function setHomeVisible(active) {
    homeVisibility.active = active;
    for (const listener of homeListeners) {
        listener();
    }
}

export class BrandedHome extends Component {
    static template = "erpforge_entra_sso.BrandedHome";
    props = useProps({ ...standardActionServiceProps });

    setup() {
        this.orm = useService("orm");
        this.menuService = useService("menu");
        this.actionService = useService("action");
        this.state = proxy({ data: null, failed: false });
        onWillStart(() => this.load());
        let visible = false;
        onMounted(() => {
            visible = true;
            setHomeVisible(true);
            if (this.state.data && !this.state.data.enabled) {
                this.openDefaultApp();
            }
        });
        onWillUnmount(() => {
            if (visible) {
                setHomeVisible(false);
            }
        });
    }

    async load() {
        this.state.failed = false;
        try {
            this.state.data = await this.orm.call("res.users", "entra_get_branded_home", []);
        } catch {
            this.state.failed = true;
        }
    }

    get homeStyle() {
        const color = this.state.data?.color;
        const safe = typeof color === "string" && COLOR.test(color) ? color : "#1f3a5f";
        return "--erpforge-home-color: " + safe + ";";
    }

    async openApp(app, ev) {
        if (
            ev &&
            (ev.button !== 0 || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.altKey)
        ) {
            return;
        }
        ev?.preventDefault();
        let menu = this.menuService.getMenu(app.id);
        if (!menu) {
            await this.menuService.reload();
            menu = this.menuService.getMenu(app.id);
        }
        if (menu) {
            await this.menuService.selectMenu(menu);
        } else {
            await this.load();
        }
    }

    async openDefaultApp() {
        const apps = this.menuService.getApps();
        if (apps.length) {
            await this.menuService.selectMenu(apps[0]);
        }
    }
}

registry.category("actions").add("erpforge_entra_sso.branded_home", BrandedHome);

patch(NavBar.prototype, {
    setup() {
        super.setup(...arguments);
        this.entraHomeState = proxy({ active: homeVisibility.active });
        const listener = () => {
            this.entraHomeState.active = homeVisibility.active;
        };
        homeListeners.add(listener);
        onWillUnmount(() => homeListeners.delete(listener));
        if (home && home.legacy_action_id) {
            // Let the earlier module render its app menu; this module supplies
            // the back button inside apps.
            Object.defineProperty(this, "optivantageShowBackHome", {
                configurable: true,
                get: () => false,
            });
        }
    },
    get currentApp() {
        if (home && this.entraHomeState?.active) {
            return false;
        }
        return super.currentApp;
    },
    get entraBrandedHomeEnabled() {
        return Boolean(home);
    },
    get entraShowBackHome() {
        return Boolean(home) && !(this.entraHomeState?.active ?? homeVisibility.active);
    },
    async entraOpenBrandedHome() {
        if (!home) {
            return;
        }
        this._closeAppMenuSidebar();
        await this.actionService.doAction(home.action_id, { clearBreadcrumbs: true });
    },
});

// Redirect the earlier home page while this feature is enabled.
// Intercepting actions works regardless of the order in which the modules load.
if (home && home.legacy_action_id) {
    patch(ActionPlugin.prototype, {
        setup() {
            super.setup(...arguments);
            const doAction = this.doAction;
            const loadState = this.loadState;
            const legacyId = home.legacy_action_id;
            this.doAction = (actionRequest, options = {}) => {
                const isLegacy =
                    actionRequest === legacyId ||
                    actionRequest === "optivantage_home.action_home" ||
                    actionRequest === "optivantage_home.home" ||
                    (Boolean(home.legacy_path) && actionRequest === home.legacy_path) ||
                    (actionRequest &&
                        typeof actionRequest === "object" &&
                        actionRequest.type === "ir.actions.client" &&
                        actionRequest.id === legacyId);
                if (!isLegacy) {
                    return doAction(actionRequest, options);
                }
                const redirectOptions = {
                    ...options,
                    clearBreadcrumbs: true,
                    onActionReady: undefined,
                };
                delete redirectOptions.newStack;
                delete redirectOptions.index;
                return doAction(home.action_id, redirectOptions);
            };
            // URL loading and browser history use Odoo's internal action manager,
            // bypassing the instance's doAction method above.
            this.loadState = async (state = router.current) => {
                const action = state?.action ?? state?.actionStack?.at(-1)?.action;
                const value = action === undefined || action === null ? "" : String(action);
                const legacyRoutes = [
                    String(legacyId),
                    "optivantage_home.action_home",
                    "optivantage_home.home",
                    `action-${legacyId}`,
                    "action-optivantage_home.action_home",
                    "action-optivantage_home.home",
                ];
                if (home.legacy_path) {
                    legacyRoutes.push(home.legacy_path);
                }
                if (value && legacyRoutes.includes(value)) {
                    // Odoo pushes a new history entry when the URL changes.
                    // Replace the old URL first so Back and Forward keep working.
                    const action = home.path || home.action_id;
                    const nextState = { actionStack: [{ action }], action };
                    const nextUrl = router.stateToUrl(nextState);
                    browser.history.replaceState({ nextState }, "", nextUrl);
                    await doAction(home.action_id, {
                        clearBreadcrumbs: true,
                        loadState: true,
                        replace: true,
                    });
                    return true;
                }
                return loadState(state);
            };
        },
    });
}
