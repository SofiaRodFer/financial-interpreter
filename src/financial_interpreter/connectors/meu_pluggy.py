from __future__ import annotations

import re
from dataclasses import dataclass
from getpass import getpass
from pathlib import Path
from typing import Any, Protocol

from financial_interpreter.infrastructure.keychain import SecretStore


class MeuPluggyError(RuntimeError):
    """Erro base do conector do Meu Pluggy."""


class CredentialsNotConfigured(MeuPluggyError):
    pass


class InteractiveAuthenticationRequired(MeuPluggyError):
    """A sessão por código precisa de uma confirmação única da usuária."""


class AuthChallengeRequired(MeuPluggyError):
    pass


class LoginFlowChanged(MeuPluggyError):
    pass


class CollectorNotConfigured(MeuPluggyError):
    pass


class MeuPluggyCollector(Protocol):
    async def collect(self, page: Any) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class MeuPluggyConfig:
    overview_url: str = "https://meu.pluggy.ai/overview"
    login_method: str = "code"
    user_data_dir: Path = Path("data/playwright/meu-pluggy")
    headless: bool = True
    timeout_ms: int = 30_000
    user_key: str = "meu-pluggy-email"
    email: str | None = None
    password_key: str = "meu-pluggy-password"
    password: str | None = None
    email_selector: str = "input[type='email']"
    password_selector: str = "input[type='password']"
    submit_selector: str = "button[type='submit']"


@dataclass(frozen=True)
class BrowserSyncResult:
    status: str
    records: list[dict[str, Any]]
    message: str = ""


class MeuPluggyBrowserConnector:
    """Coleta autenticada local, sem expor cookies ou tokens internos."""

    _challenge_pattern = re.compile(r"mfa|captcha|aprova|autoriza", re.I)
    _otp_selector = (
        "input[autocomplete='one-time-code'], input[inputmode='numeric'], "
        "input[name*='code' i], input[id*='code' i], input[name*='otp' i], input[id*='otp' i]"
    )

    def __init__(
        self,
        secrets: SecretStore,
        config: MeuPluggyConfig | None = None,
        collector: MeuPluggyCollector | None = None,
    ) -> None:
        self.secrets = secrets
        self.config = config or MeuPluggyConfig()
        self.collector = collector

    async def sync(self) -> BrowserSyncResult:
        return await self._run(headless=self.config.headless, collect=True)

    async def bootstrap(self, wait_seconds: int = 300) -> BrowserSyncResult:
        """Conclui a primeira autenticação por código no perfil persistente."""
        return await self._run(
            headless=False,
            collect=False,
            wait_seconds=wait_seconds,
            allow_interactive=True,
        )

    async def _run(
        self,
        *,
        headless: bool,
        collect: bool,
        wait_seconds: int = 0,
        allow_interactive: bool = False,
    ) -> BrowserSyncResult:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise MeuPluggyError(
                "Playwright não está instalado. Instale as dependências do projeto."
            ) from exc

        self.config.user_data_dir.mkdir(parents=True, exist_ok=True)
        async with async_playwright() as playwright:
            context = await playwright.chromium.launch_persistent_context(
                user_data_dir=str(self.config.user_data_dir),
                headless=headless,
                locale="pt-BR",
                timezone_id="America/Sao_Paulo",
            )
            try:
                page = context.pages[0] if context.pages else await context.new_page()
                await page.goto(
                    self.config.overview_url,
                    wait_until="domcontentloaded",
                    timeout=self.config.timeout_ms,
                )
                await self._wait_for_initial_state(page)
                if not await self._is_authenticated(page):
                    page = await self._login(page, context)
                if allow_interactive and not await self._is_authenticated(page):
                    await self._complete_otp(page)
                if not await self._is_authenticated(page) and wait_seconds:
                    page = await self._wait_for_authentication(page, wait_seconds, context)
                if not await self._is_authenticated(page):
                    raise InteractiveAuthenticationRequired(
                        "O Meu Pluggy enviou um código de acesso. Conclua a autenticação no perfil persistente "
                        f"{self.config.user_data_dir} e tente sincronizar novamente."
                    )
                if not collect:
                    return BrowserSyncResult(status="authenticated", records=[])
                if self.collector is None:
                    raise CollectorNotConfigured(
                        "A sessão está pronta, mas os coletores de transações ainda não foram configurados"
                    )
                records = await self.collector.collect(page)
                if not records:
                    raise MeuPluggyError("A coleta retornou zero registros; sincronização não salva")
                return BrowserSyncResult(status="synchronized", records=records)
            finally:
                await context.close()

    async def _wait_for_authentication(self, page: Any, wait_seconds: int, context: Any) -> Any:
        for _ in range(wait_seconds):
            candidates = [page, *context.pages]
            for candidate in dict.fromkeys(candidates):
                try:
                    if await self._is_authenticated(candidate):
                        return candidate
                except Exception:
                    continue
            await page.wait_for_timeout(1_000)
        return page

    async def _wait_for_initial_state(self, page: Any) -> None:
        email_field = page.locator(self.config.email_selector)
        password_field = page.locator(self.config.password_selector)
        social_field = page.get_by_text(re.compile(r"login\s+com\s+(google|facebook|github|microsoft)", re.I))
        for _ in range(60):
            if await self._is_authenticated(page):
                return
            if (
                await email_field.count() > 0
                or await password_field.count() > 0
                or await social_field.count() > 0
            ):
                return
            await page.wait_for_timeout(500)

    async def _is_authenticated(self, page: Any) -> bool:
        url = (page.url or "").lower()
        if "login" in url or "signin" in url or "auth" in url:
            return False
        if await page.get_by_role(
            "heading", name=re.compile(r"overview|dashboard|vis[aã]o geral|in[ií]cio", re.I)
        ).count() > 0:
            return True
        return await page.get_by_text(re.compile(r"sair|logout", re.I)).count() > 0

    async def _login(self, page: Any, context: Any) -> Any:
        if self.config.login_method in {"google", "facebook", "github", "microsoft"}:
            return await self._login_social(page, context)

        email = self.config.email or self.secrets.get(self.config.user_key)
        if not email:
            raise CredentialsNotConfigured(
                "E-mail do Meu Pluggy não encontrado no Keychain"
            )
        email_field = page.locator(self.config.email_selector)
        if await email_field.count() == 0:
            email_field = page.get_by_role("textbox", name=re.compile(r"e-?mail", re.I))
        try:
            await email_field.first.wait_for(state="visible", timeout=self.config.timeout_ms)
        except Exception:
            if await self._has_challenge(page):
                raise AuthChallengeRequired("O Meu Pluggy exige uma etapa adicional de autenticação")
            raise LoginFlowChanged("Campo de e-mail não encontrado no login por código do Meu Pluggy")
        await email_field.first.fill(email)
        if await page.locator(self.config.submit_selector).count() == 0:
            raise LoginFlowChanged("Botão de envio não encontrado no login do Meu Pluggy")
        password_field = page.locator(self.config.password_selector)
        password_was_present = await password_field.count() > 0
        password = self.config.password or self.secrets.get(self.config.password_key)
        if password_was_present:
            if not password:
                raise CredentialsNotConfigured(
                    "O Meu Pluggy solicitou senha, mas MEU_PLUGGY_PASSWORD não está configurada"
                )
            await password_field.first.fill(password)
        await page.locator(self.config.submit_selector).first.click()
        await page.wait_for_timeout(1_000)
        if not password_was_present and await password_field.count() > 0:
            if not password:
                raise CredentialsNotConfigured(
                    "O Meu Pluggy solicitou senha, mas MEU_PLUGGY_PASSWORD não está configurada"
                )
            await password_field.first.fill(password)
            if await page.locator(self.config.submit_selector).count() == 0:
                raise LoginFlowChanged("Botão de confirmação não encontrado no Meu Pluggy")
            await page.locator(self.config.submit_selector).first.click()
            await page.wait_for_timeout(1_000)
        if await self._has_challenge(page):
            raise AuthChallengeRequired("O Meu Pluggy exige uma etapa adicional de autenticação")

        return page

    async def _login_social(self, page: Any, context: Any) -> Any:
        provider = self.config.login_method.capitalize()
        pattern = re.compile(rf"login\s+com\s+{re.escape(provider)}", re.I)
        social_text = page.get_by_text(pattern)
        try:
            await social_text.first.wait_for(state="visible", timeout=self.config.timeout_ms)
        except Exception:
            pass
        button = page.get_by_role("button", name=pattern)
        if await button.count() == 0:
            button = social_text
        if await button.count() == 0:
            raise LoginFlowChanged(f"Botão de login social do provedor {provider} não encontrado")

        existing_pages = set(context.pages)
        await button.first.click()
        await page.wait_for_timeout(1_500)
        new_pages = [candidate for candidate in context.pages if candidate not in existing_pages]
        for candidate in new_pages:
            try:
                await candidate.wait_for_load_state("domcontentloaded", timeout=self.config.timeout_ms)
            except Exception:
                pass
            if await self._is_authenticated(candidate):
                return candidate
        return page

    async def _complete_otp(self, page: Any) -> None:
        otp_field = page.locator(self._otp_selector)
        for _ in range(30):
            if await otp_field.count() > 0:
                break
            if await self._is_authenticated(page):
                return
            await page.wait_for_timeout(500)
        if await otp_field.count() == 0:
            return
        code = getpass("Código recebido por e-mail: ").strip()
        if not code:
            raise InteractiveAuthenticationRequired("Nenhum código de acesso foi informado")
        await otp_field.first.fill(code)
        submit = page.get_by_role(
            "button", name=re.compile(r"verificar|continuar|confirmar|entrar|enviar", re.I)
        )
        if await submit.count() > 0:
            await submit.first.click()
        else:
            await otp_field.first.press("Enter")
        await page.wait_for_timeout(1_000)

    async def _has_challenge(self, page: Any) -> bool:
        return await page.get_by_text(self._challenge_pattern).count() > 0
