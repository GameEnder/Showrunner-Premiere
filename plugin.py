"""WanGP extension plugin adding Adobe Premiere Pro project export to Showrunner."""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Dict, Union

from shared.utils import plugins as wgp_plugins
from shared.utils.plugins import WAN2GPPlugin

from .showrunner_bridge import install_premiere_extension

PlugIn_Name = "Showrunner Premiere Export"
PlugIn_Id = "ShowrunnerPremiereExport"


class ShowrunnerPremierePlugin(WAN2GPPlugin):
    """Hooks Showrunner's FastAPI app to inject native Adobe Premiere Pro export controls and endpoints."""

    def __init__(self):
        super().__init__()
        self.name = PlugIn_Name
        self.version = "1.1.0"
        self.description = (
            "Adds native Adobe Premiere Pro (.prproj) export directly inside Showrunner."
        )
        self._hooked = False

    def setup_ui(self) -> None:
        self._try_hook_showrunner()

    def post_ui_setup(self, components: Dict[str, Any]) -> Dict[Any, Union[Any, Dict[str, Any]]]:
        self._try_hook_showrunner()
        return {}

    def _try_hook_showrunner(self) -> bool:
        if self._hooked:
            return True
        web_app = wgp_plugins._ACTIVE_WEB_APPS.get("/showrunner")
        if web_app is None:
            return False
        if getattr(web_app.factory, "_premiere_wrapped", False):
            self._hooked = True
            return True

        original_factory = web_app.factory

        def wrapped_factory():
            app = original_factory()
            owner = getattr(original_factory, "__self__", None)
            showrunner = getattr(owner, "showrunner", None)
            if showrunner is not None:
                install_premiere_extension(app, showrunner)
            else:
                print("[Showrunner-Premiere] Warning: Could not resolve Showrunner service instance.")
            return app

        wrapped_factory._premiere_wrapped = True
        wgp_plugins._ACTIVE_WEB_APPS["/showrunner"] = replace(web_app, factory=wrapped_factory)
        self._hooked = True
        print("[Showrunner-Premiere] Integrated Adobe Premiere Pro export into Showrunner.")
        return True
