# SPDX-License-Identifier: Apache-2.0
from odoo import http
from odoo.http import request
from odoo.tools.misc import file_path
from werkzeug.wrappers import Response

from ..models.branded_home import main_company


class BrandedHomeLogo(http.Controller):
    @http.route("/erpforge_entra_sso/home/logo", type="http", auth="user", methods=["GET"], sitemap=False)
    def home_logo(self, **kw):
        company = main_company(request.env)
        if not request.env.user._is_internal() or not company:
            return Response("Not Found", status=404, headers={"Cache-Control": "no-store"})
        logo = company._entra_login_logo_bytes()
        if logo is None:
            with open(file_path("erpforge_entra_sso/static/src/img/placeholder-logo.svg"), "rb") as handle:
                raw, mimetype = handle.read(), "image/svg+xml"
        else:
            raw, mimetype = logo
        return Response(
            raw,
            status=200,
            headers={
                "Content-Type": mimetype,
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
            },
        )
