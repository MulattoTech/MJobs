"""Focused synthetic Chromium acceptance for Breezy DOM interruption safety."""
import unittest

from playwright.sync_api import sync_playwright

from services.applications.adapters.breezy import BreezyApplicationAdapter
from workers.operations import OperationCancelled


class FleetT06BreezyDomTests(unittest.TestCase):
    def test_projection_is_review_only_and_cancellation_precedes_dom_access(self):
        private_email = "PRIVATE_T06_BREEZY_DOM_EMAIL"
        private_answer = "PRIVATE_T06_BREEZY_DOM_ANSWER"
        html = f"""
        <form id="application">
          <label for="email">Email address</label>
          <input id="email" name="email" type="email" required value="{private_email}">
          <label for="custom">Describe work authorization details</label>
          <input id="custom" name="custom" type="text" value="{private_answer}">
          <button type="submit">Submit application</button>
        </form>
        """
        adapter = BreezyApplicationAdapter()
        page_access = []

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.set_content(html)
                page.evaluate("""() => {
                    window.submitCount = 0;
                    document.querySelector('form').addEventListener('submit', event => {
                      event.preventDefault();
                      window.submitCount += 1;
                    });
                }""")

                analysis = adapter.analyze_page(page)
                self.assertTrue(adapter.requires_human_review(analysis), analysis)
                self.assertNotIn(private_email, repr(analysis))
                self.assertNotIn(private_answer, repr(analysis))
                self.assertEqual(page.locator("#email").input_value(), private_email)
                self.assertEqual(page.locator("#custom").input_value(), private_answer)
                self.assertEqual(page.evaluate("window.submitCount"), 0)
                self.assertEqual(page.url, "about:blank")

                class GuardedPage:
                    def locator(self, selector):
                        page_access.append(selector)
                        return page.locator(selector)

                def cancelled():
                    raise OperationCancelled("synthetic cancellation")

                with self.assertRaises(OperationCancelled):
                    adapter.analyze_page(GuardedPage(), check=cancelled)

                self.assertEqual(page_access, [])
                self.assertEqual(page.locator("#email").input_value(), private_email)
                self.assertEqual(page.locator("#custom").input_value(), private_answer)
                self.assertEqual(page.evaluate("window.submitCount"), 0)
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
