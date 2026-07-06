"""
Login to itajai.e-publica.net using Playwright.
"""

import os
import re
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

load_dotenv()

ALIAS = os.environ["SITE_ALIAS"]
CPF = os.environ["SITE_CPF"]
PASSWORD = os.environ["SITE_PASSWORD"]
ENTITY_CLIENT_ID = os.environ.get("SITE_ENTITY_CLIENT_ID", "401")  # Fundação Cultural de Itajaí – FCI

URL = f"https://itajai.e-publica.net/epublica/web/#/{ALIAS}/login"


def login(page) -> None:
    """Log in and select the correct entity."""
    print(f"Navigating to {URL} ...")
    page.goto(URL, wait_until="commit", timeout=60_000)
    # Wait for Angular to render the login form instead of waiting on resources.
    # The new layout leads with an Alias field; older layouts led with CPF. Wait for
    # whichever renders first so this works across both.
    page.locator("#alias, #cpf").first.wait_for(state="visible", timeout=60_000)
    page.locator(".pg-loading-screen").wait_for(state="hidden", timeout=30_000)

    # New layout: the alias moved from the URL into a required form field. Fill it only
    # when present so the flow still works if the vendor reverts the layout.
    alias_field = page.locator("#alias")
    if alias_field.count() and alias_field.first.is_visible():
        alias_field.first.press_sequentially(ALIAS)

    page.locator("#cpf").press_sequentially(CPF)
    page.locator("#password").press_sequentially(PASSWORD)
    # Submit button was renamed "Login" -> "Acessar" (#btnLogin) and stays disabled until the
    # form validates; Playwright's click auto-waits for it to become enabled.
    submit = page.locator("#btnLogin")
    if not submit.count():
        submit = page.get_by_role("button", name=re.compile("Acessar|Login"))
    submit.first.click()
    page.wait_for_url(lambda url: "login" not in url, timeout=15_000, wait_until="commit")
    page.locator(".pg-loading-screen").wait_for(state="hidden", timeout=15_000)

    # Navigate to GRU module and switch to the correct entity
    gru_url = f"https://itajai.e-publica.net/epublica/web/#/{ALIAS}/gru"
    page.goto(gru_url, wait_until="commit", timeout=60_000)
    page.locator(".pg-loading-screen").wait_for(state="hidden", timeout=15_000)
    # Wait for the entity selector to appear in the nav (always contains the exercise year)
    page.wait_for_function(
        "() => { const nav = document.querySelector('nav'); return nav && /\\(\\d{4}\\)/.test(nav.innerText); }",
        timeout=15_000,
    )

    # Check if entity switch is needed
    entity_text = page.evaluate("""() => {
        const lis = document.querySelectorAll('nav li');
        const li = Array.from(lis).find(el => /\\(\\d{4}\\)/.test(el.textContent));
        return li ? li.textContent.trim() : '';
    }""")
    print(f"Current entity: {entity_text!r}")

    if ENTITY_CLIENT_ID not in entity_text and "FCI" not in entity_text:
        print(f"Selecting entity (cliente {ENTITY_CLIENT_ID}) ...")
        page.evaluate("""() => {
            const lis = document.querySelectorAll('nav li');
            const li = Array.from(lis).find(el => /\\(\\d{4}\\)/.test(el.textContent));
            if (li) (li.querySelector('[ng-click]') || li.firstElementChild || li).click();
        }""")
        page.wait_for_selector(".modal-content table tbody tr", state="visible")
        page.evaluate(
            f"""() => {{
                const rows = document.querySelectorAll('.modal-content table tbody tr');
                for (const row of rows) {{
                    if (row.textContent.includes('{ENTITY_CLIENT_ID}')) {{ row.click(); break; }}
                }}
            }}"""
        )
        page.get_by_role("button", name="Confirmar").click()
        page.wait_for_function(
            "() => /\\(\\d{4}\\)/.test(document.querySelector('nav').innerText) && document.querySelector('nav').innerText.includes('FCI')",
            timeout=15_000,
        )
        print("Entity selected.")
    else:
        print("Entity already set correctly.")


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()

        login(page)

        page.screenshot(path="debug_after_login.png")
        print(f"Current URL: {page.url}")
        print("Done. Check debug_after_login.png for result.")

        browser.close()


if __name__ == "__main__":
    main()
