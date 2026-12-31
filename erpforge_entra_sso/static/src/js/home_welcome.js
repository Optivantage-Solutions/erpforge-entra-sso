// SPDX-License-Identifier: Apache-2.0
import { proxy } from "@odoo/owl";
import { patch } from "@web/core/utils/patch";
import { session } from "@web/session";
import { WebClient } from "@web/webclient/webclient";

const COLOR = /^#[0-9a-fA-F]{6}$/;

patch(WebClient.prototype, {
    setup() {
        super.setup();
        const welcome = session.erpforge_home_welcome;
        this.entraHomeWelcome = welcome && typeof welcome.text === "string" ? welcome : null;
        this.entraHomeWelcomeKey = [
            "erpforge_entra_sso.home_welcome",
            session.db,
            session.uid,
            this.entraHomeWelcome ? this.entraHomeWelcome.company_id : "",
        ].join(".");
        let dismissed = false;
        try {
            dismissed = Boolean(
                this.entraHomeWelcome &&
                window.sessionStorage.getItem(this.entraHomeWelcomeKey) ===
                    this.entraHomeWelcome.text
            );
        } catch {
            // Storage can be unavailable; the banner still works for this page.
        }
        this.entraHomeWelcomeState = proxy({ dismissed });
    },

    get entraHomeWelcomeStyle() {
        const color = this.entraHomeWelcome?.color;
        return typeof color === "string" && COLOR.test(color)
            ? "--erpforge-welcome-color: " + color + ";"
            : "";
    },

    dismissEntraHomeWelcome() {
        this.entraHomeWelcomeState.dismissed = true;
        try {
            window.sessionStorage.setItem(
                this.entraHomeWelcomeKey,
                this.entraHomeWelcome.text
            );
        } catch {
            // Dismissal still applies until the page is reloaded.
        }
    },
});
