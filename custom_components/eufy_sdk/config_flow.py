"""Config flow for eufy_sdk — connect to the bridge, then drive 2FA/captcha to login."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    EufySdkApiClient,
    EufySdkApiClientCommunicationError,
    EufySdkApiClientError,
)
from .const import (
    CONF_BATTERY_TWO_WAY_AUDIO,
    CONF_GO2RTC_RTSP_PORT,
    CONF_HOST,
    CONF_LIVE_OUTPUT_RESOLUTION,
    CONF_POLL_INTERVAL,
    CONF_PORT,
    CONF_SOC_REFRESH,
    DEFAULT_GO2RTC_RTSP_PORT,
    DEFAULT_LIVE_OUTPUT_RESOLUTION,
    DEFAULT_POLL_INTERVAL_MIN,
    DEFAULT_PORT,
    DEFAULT_SOC_REFRESH_SEC,
    DOMAIN,
    LOGGER,
)

if TYPE_CHECKING:
    from homeassistant.helpers.service_info.hassio import HassioServiceInfo


class EufySdkFlowHandler(config_entries.ConfigFlow, domain=DOMAIN):
    """Ask for the bridge address, then walk the user through login (2FA / captcha)."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,  # noqa: ARG004
    ) -> EufySdkOptionsFlow:
        """Return the options flow (poll interval)."""
        return EufySdkOptionsFlow()

    def __init__(self) -> None:
        """Hold the in-flight bridge connection across steps."""
        self._client: EufySdkApiClient | None = None
        self._host: str = ""
        self._port: int = DEFAULT_PORT
        self._go2rtc_rtsp_port: int = DEFAULT_GO2RTC_RTSP_PORT
        # eufy's reason for refusing the last login step, for the `login_refused`
        # error to show.
        self._refusal: str = ""

    def _set_bridge_fields(self, data: dict[str, Any]) -> None:
        """Store bridge form/discovery fields on the in-progress flow."""
        self._host = str(data[CONF_HOST]).strip()
        # NumberSelector hands back a float (3012.0); int-ify it for URLs.
        self._port = int(data[CONF_PORT])
        self._go2rtc_rtsp_port = int(
            data.get(CONF_GO2RTC_RTSP_PORT, DEFAULT_GO2RTC_RTSP_PORT)
        )

    def _bridge_schema(self, defaults: dict[str, Any]) -> vol.Schema:
        """Return the shared bridge address form schema."""
        return vol.Schema(
            {
                vol.Required(
                    CONF_HOST,
                    default=defaults.get(CONF_HOST, vol.UNDEFINED),
                ): selector.TextSelector(),
                vol.Required(
                    CONF_PORT,
                    default=defaults.get(CONF_PORT, DEFAULT_PORT),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1, max=65535, mode=selector.NumberSelectorMode.BOX
                    ),
                ),
                vol.Required(
                    CONF_GO2RTC_RTSP_PORT,
                    default=defaults.get(
                        CONF_GO2RTC_RTSP_PORT, DEFAULT_GO2RTC_RTSP_PORT
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1, max=65535, mode=selector.NumberSelectorMode.BOX
                    ),
                ),
            }
        )

    async def async_step_reauth(
        self,
        entry_data: dict[str, Any],
    ) -> config_entries.ConfigFlowResult:
        """
        Re-drive login when the bridge loses auth after setup.

        The coordinator raises `ConfigEntryAuthFailed` when the bridge auth is non-`ok`
        (session expired → a fresh 2FA/captcha is needed). HA starts a reauth flow and
        calls this; we reconnect and reuse the `twofa` / `captcha` steps so the user can
        complete the challenge from inside HA.
        """
        self._host = entry_data[CONF_HOST]
        self._port = int(entry_data[CONF_PORT])
        self._go2rtc_rtsp_port = int(
            entry_data.get(CONF_GO2RTC_RTSP_PORT, DEFAULT_GO2RTC_RTSP_PORT)
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self,
        user_input: dict[str, Any] | None = None,  # noqa: ARG002 — a bare confirm, no fields
    ) -> config_entries.ConfigFlowResult:
        """Reconnect to the bridge, then route to its current auth challenge."""
        try:
            self._client = EufySdkApiClient(
                self._host, self._port, async_get_clientsession(self.hass)
            )
            await self._client.connect()
        except EufySdkApiClientCommunicationError as err:
            LOGGER.warning("bridge reconnect for reauth failed: %s", err)
            return self.async_show_form(
                step_id="reauth_confirm",
                errors={"base": "cannot_connect"},
                description_placeholders={"host": self._host},
            )
        return await self._continue_auth()

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Step 1: the bridge's host + port."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._set_bridge_fields(user_input)
            await self.async_set_unique_id(f"{self._host}:{self._port}")
            self._abort_if_unique_id_configured()
            try:
                self._client = EufySdkApiClient(
                    self._host, self._port, async_get_clientsession(self.hass)
                )
                await self._client.connect()
            except EufySdkApiClientCommunicationError as err:
                LOGGER.warning("bridge connect failed: %s", err)
                errors["base"] = "cannot_connect"
            else:
                if aborted := await self._abort_if_bridge_configured():
                    return aborted
                return await self._continue_auth()

        return self.async_show_form(
            step_id="user",
            data_schema=self._bridge_schema(user_input or {}),
            errors=errors,
        )

    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Update the bridge API port or the published RTSP port."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            self._set_bridge_fields(user_input)
            await self.async_set_unique_id(entry.unique_id)
            self._abort_if_unique_id_mismatch()
            try:
                self._client = EufySdkApiClient(
                    self._host, self._port, async_get_clientsession(self.hass)
                )
                await self._client.connect()
                await self._client.close()
            except EufySdkApiClientCommunicationError as err:
                LOGGER.warning("bridge reconnect for reconfigure failed: %s", err)
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates=self._entry_data()
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self._bridge_schema(user_input or dict(entry.data)),
            errors=errors,
        )

    async def async_step_hassio(
        self,
        discovery_info: HassioServiceInfo,
    ) -> config_entries.ConfigFlowResult:
        """Handle Home Assistant Supervisor add-on discovery."""
        config = discovery_info.config
        try:
            self._host = str(config[CONF_HOST]).strip()
            self._port = int(config[CONF_PORT])
            self._go2rtc_rtsp_port = int(
                config.get(CONF_GO2RTC_RTSP_PORT)
                or config.get("rtsp_port")
                or DEFAULT_GO2RTC_RTSP_PORT
            )
        except (KeyError, TypeError, ValueError):
            return self.async_abort(reason="invalid_discovery_info")

        if not self._host:
            return self.async_abort(reason="invalid_discovery_info")

        self.context["title_placeholders"] = {
            "name": discovery_info.name,
            "host": f"{self._host}:{self._port}",
        }

        # The add-on re-announces its Supervisor gateway address on every start. When
        # this bridge already has an entry, refresh its addresses and drop the discovery
        # so it isn't offered again, but do NOT clobber an address the user pinned that
        # still works: unpublishing the add-on's host ports makes the gateway address
        # unreachable while the add-on hostname still reaches it (#142). Adopt the
        # discovered address only when it already matches, or when the stored one is
        # no longer reachable, so discovery still recovers an entry gone stale.
        existing = self._find_existing_entry(discovery_info.uuid)
        if existing is not None:
            keep_stored = not self._discovery_matches_entry(
                existing
            ) and await self._entry_host_reachable(existing)
            return self.async_update_reload_and_abort(
                existing,
                data_updates=None if keep_stored else self._entry_data(),
                reason="already_configured",
                reload_even_if_entry_is_unchanged=False,
            )
        await self.async_set_unique_id(discovery_info.uuid)
        self._abort_if_unique_id_configured(updates=self._entry_data())

        try:
            self._client = EufySdkApiClient(
                self._host, self._port, async_get_clientsession(self.hass)
            )
            await self._client.connect()
        except EufySdkApiClientCommunicationError as err:
            LOGGER.warning("discovered bridge connect failed: %s", err)
            return self.async_abort(reason="cannot_connect")

        if aborted := await self._abort_if_bridge_configured():
            return aborted
        return await self.async_step_hassio_confirm()

    async def _abort_if_bridge_configured(
        self,
    ) -> config_entries.ConfigFlowResult | None:
        """
        Abort when an entry already holds this bridge, under whatever address.

        An add-on is discovered at its Supervisor address, while the same bridge may
        have been added by LAN IP or hostname, so only its `bridgeId` tells them
        apart. A new entry takes that id as its unique id. An older bridge has none,
        so nothing changes.
        """
        if self._client is None:
            return None
        try:
            await self._client.auth_status()
        except EufySdkApiClientError:
            return None
        bridge_id = self._client.bridge_id
        if not bridge_id:
            return None
        if any(e.unique_id == bridge_id for e in self._async_current_entries()):
            await self._client.close()
            self._client = None
            return self.async_abort(reason="already_configured")
        await self.async_set_unique_id(bridge_id, raise_on_progress=False)
        return None

    async def async_step_hassio_confirm(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Confirm setup from add-on discovery before creating/updating an entry."""
        if user_input is not None:
            return await self._continue_auth()

        return self.async_show_form(
            step_id="hassio_confirm",
            description_placeholders={
                "host": f"{self._host}:{self._port}",
                "rtsp": f"{self._host}:{self._go2rtc_rtsp_port}",
            },
        )

    async def _continue_auth(self) -> config_entries.ConfigFlowResult:
        """Route to the right step for the bridge's current auth state."""
        if self._client is None:
            return self.async_abort(reason="cannot_connect")
        try:
            auth = await self._client.auth_status()
        except EufySdkApiClientError as err:
            LOGGER.error("auth.status failed: %s", err)
            await self._client.close()
            self._client = None
            return self.async_abort(reason="cannot_connect")

        state = auth.get("state")
        if state == "ok":
            return await self._complete_auth()
        if state == "require_2fa":
            return await self.async_step_twofa()
        if state == "require_captcha":
            return await self.async_step_captcha()
        # "pending": ask the bridge for a challenge, then re-route.
        await self._client.retrigger_auth()
        return await self._continue_auth()

    async def _complete_auth(self) -> config_entries.ConfigFlowResult:
        """Close the setup client and create or update the config entry."""
        if self._client is not None:
            await self._client.close()  # the coordinator opens its own connection
            self._client = None
        if self.source == config_entries.SOURCE_REAUTH:
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data_updates={}
            )
        return self.async_create_entry(
            title=f"eufy bridge ({self._host})",
            data=self._entry_data(),
        )

    def _entry_data(self) -> dict[str, Any]:
        """Return the config-entry data for the current bridge/go2rtc addresses."""
        return {
            CONF_HOST: self._host,
            CONF_PORT: self._port,
            CONF_GO2RTC_RTSP_PORT: self._go2rtc_rtsp_port,
        }

    def _discovery_matches_entry(self, entry: config_entries.ConfigEntry) -> bool:
        """Whether the discovered address already equals the entry's stored one."""
        try:
            return (
                str(entry.data.get(CONF_HOST)).strip() == self._host
                and int(entry.data[CONF_PORT]) == self._port
            )
        except (KeyError, TypeError, ValueError):
            return False

    async def _entry_host_reachable(self, entry: config_entries.ConfigEntry) -> bool:
        """Whether the bridge is reachable at the entry's currently stored host/port."""
        try:
            host = str(entry.data[CONF_HOST]).strip()
            port = int(entry.data[CONF_PORT])
        except (KeyError, TypeError, ValueError):
            return False
        if not host:
            return False
        client = EufySdkApiClient(host, port, async_get_clientsession(self.hass))
        try:
            await client.connect()
        except EufySdkApiClientError:
            return False
        else:
            return True
        finally:
            await client.close()

    def _find_existing_entry(
        self, discovery_uuid: str
    ) -> config_entries.ConfigEntry | None:
        """Find an existing add-on/manual entry that represents this bridge."""
        for entry in self._async_current_entries():
            if entry.unique_id == discovery_uuid:
                return entry
            try:
                same_bridge = (
                    entry.data.get(CONF_HOST) == self._host
                    and int(entry.data[CONF_PORT]) == self._port
                )
            except (KeyError, TypeError, ValueError):
                same_bridge = False
            if same_bridge:
                return entry
        return None

    def _login_refused(self, err: EufySdkApiClientError | None) -> str:
        """
        Note eufy's refusal of a login step and return the form error to show.

        The bridge replies with eufy's own reason (a cooldown, an expired captcha). It
        used to escape the step as an unhandled error, which Home Assistant shows as
        "Unknown error occurred"; shown on the form, the user can see why and wait.
        """
        if err is None:
            self._refusal = "eufy did not accept the login; see the bridge log for why"
        else:
            LOGGER.warning("eufy refused the login step: %s", err)
            self._refusal = str(err)
        return "login_refused"

    async def async_step_twofa(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Submit the 2FA code that was sent to the account."""
        if self._client is None:
            return self.async_abort(reason="cannot_connect")
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get("resend"):
                await self._client.retrigger_auth()
                return await self._continue_auth()
            try:
                auth = await self._client.submit_2fa(str(user_input["code"]))
            except EufySdkApiClientCommunicationError as err:
                LOGGER.error("2FA submit could not reach the bridge: %s", err)
                errors["base"] = "cannot_connect"
            except EufySdkApiClientError as err:
                errors["base"] = self._login_refused(err)
            else:
                if auth.get("state") == "ok":
                    return await self._continue_auth()
                errors["base"] = (
                    "invalid_2fa"
                    if auth.get("state") == "require_2fa"
                    else self._login_refused(None)
                )

        return self.async_show_form(
            step_id="twofa",
            data_schema=vol.Schema(
                {
                    vol.Required("code"): selector.TextSelector(),
                    vol.Optional("resend", default=False): selector.BooleanSelector(),
                },
            ),
            description_placeholders={"reason": self._refusal},
            errors=errors,
        )

    async def async_step_captcha(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Show the captcha image (markdown in the description) and take the answer."""
        if self._client is None:
            return self.async_abort(reason="cannot_connect")
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get("refresh"):
                await self._client.retrigger_auth()
                return await self._continue_auth()
            try:
                auth = await self._client.submit_captcha(str(user_input["answer"]))
            except EufySdkApiClientCommunicationError as err:
                LOGGER.error("captcha submit could not reach the bridge: %s", err)
                errors["base"] = "cannot_connect"
            except EufySdkApiClientError as err:
                errors["base"] = self._login_refused(err)
            else:
                # A correct answer can lead on to an email 2FA code instead of straight
                # to "ok"; only another captcha means the answer was wrong. Anything
                # else is eufy refusing the login itself (a cooldown, for one), which
                # "not accepted" would misreport as a wrong answer.
                if auth.get("state") in ("ok", "require_2fa"):
                    return await self._continue_auth()
                errors["base"] = (
                    "invalid_captcha"
                    if auth.get("state") == "require_captcha"
                    else self._login_refused(None)
                )

        auth = await self._client.auth_status()
        image = auth.get("image", "")
        return self.async_show_form(
            step_id="captcha",
            data_schema=vol.Schema(
                {
                    vol.Required("answer"): selector.TextSelector(),
                    vol.Optional("refresh", default=False): selector.BooleanSelector(),
                },
            ),
            # The frontend renders the description as markdown; embed the data-URI.
            description_placeholders={
                "image": f"![captcha]({image})"
                if image
                else "(captcha unavailable — tick refresh)",
                "reason": self._refusal,
            },
            errors=errors,
        )


class EufySdkOptionsFlow(config_entries.OptionsFlowWithReload):
    """Options: cloud poll interval (min) + Solarbank SOC-limit refresh (sec)."""

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Show and save the poll interval and the SOC-limit refresh interval."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        current_poll_interval = self.config_entry.options.get(
            CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL_MIN
        )
        soc_current = self.config_entry.options.get(
            CONF_SOC_REFRESH, DEFAULT_SOC_REFRESH_SEC
        )
        resolution = self.config_entry.options.get(
            CONF_LIVE_OUTPUT_RESOLUTION, DEFAULT_LIVE_OUTPUT_RESOLUTION
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_LIVE_OUTPUT_RESOLUTION, default=resolution
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=["default", "1080p"],
                            translation_key="live_output_resolution",
                        )
                    ),
                    vol.Required(
                        CONF_BATTERY_TWO_WAY_AUDIO,
                        default=self.config_entry.options.get(
                            CONF_BATTERY_TWO_WAY_AUDIO, False
                        ),
                    ): selector.BooleanSelector(),
                    vol.Required(
                        CONF_POLL_INTERVAL, default=current_poll_interval
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=1,
                            max=1440,
                            step=1,
                            unit_of_measurement="min",
                            mode=selector.NumberSelectorMode.BOX,
                        ),
                    ),
                    vol.Required(
                        CONF_SOC_REFRESH, default=soc_current
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=15,
                            max=3600,
                            step=5,
                            unit_of_measurement="s",
                            mode=selector.NumberSelectorMode.BOX,
                        ),
                    ),
                },
            ),
        )
