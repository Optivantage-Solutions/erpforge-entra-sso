// SPDX-License-Identifier: Apache-2.0
import { Component, onMounted, onWillStart, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { session } from "@web/session";
import { ActionPlugin, standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { NavBar } from "@web/webclient/navbar/navbar";

const home = session.erpforge_branded_home || null;
const COLOR = /^#[0-9a-fA-F]{6}$/;

export class BrandedHome extends Component {
    static template = "erpforge_entra_sso.BrandedHome";
    props = useProps({ ...standardActionServiceProps });

    setup() {
        this.orm = useService("orm");
        this.menuService = useService("menu");
        this.actionService = useService("action");
        this.state = proxy({ data: null, failed: false });
        onWillStart(() => this.load());
        onMounted(() => {
            if (this.state.data && !this.state.data.enabled) {
                this.openDefaultApp();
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
    get entraBrandedHomeEnabled() {
        return Boolean(home);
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
            this.doAction = (actionRequest, options = {}) => {
                const isLegacy =
                    actionRequest === home.legacy_action_id ||
                    actionRequest === "optivantage_home.action_home" ||
                    actionRequest === "optivantage_home.home" ||
                    (Boolean(home.legacy_path) && actionRequest === home.legacy_path) ||
                    (actionRequest &&
                        typeof actionRequest === "object" &&
                        actionRequest.type === "ir.actions.client" &&
                        actionRequest.id === home.legacy_action_id);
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
        },
    });
}
