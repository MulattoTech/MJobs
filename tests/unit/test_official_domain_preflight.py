"""No-network contract tests for the bounded employer/ATS preflight."""
import unittest

from cli.official_domain_preflight import same_job_chain

JOB = "https://stripe.com/careers/listing/software-engineer/8318509?gh_jid=8318509"
APPLY = "https://stripe.com/careers/apply/software-engineer/8318509"
ATS = "https://job-boards.greenhouse.io/embed/job_app?for=stripe&token=8318509"


class OfficialDomainPreflightTests(unittest.TestCase):
    def test_matching_first_party_apply_and_ats_chain(self):
        observed = same_job_chain(
            JOB, f'<a href="{APPLY}">Apply now</a>',
            APPLY, f'<iframe src="{ATS}"></iframe>', ATS, "8318509")
        self.assertEqual(observed["employer_domain"], "stripe.com")

    def test_rejects_unrelated_job_link(self):
        with self.assertRaisesRegex(ValueError, "RECIPROCAL_LINK_MISSING"):
            same_job_chain(JOB, '<a href="/careers">Careers</a>',
                           APPLY, f'<iframe src="{ATS}"></iframe>', ATS, "8318509")

    def test_rejects_mismatched_application_token(self):
        bad = ATS.replace("8318509", "9999999")
        with self.assertRaisesRegex(ValueError, "ATS_POSTING_MISMATCH"):
            same_job_chain(JOB, f'<a href="{APPLY}">Apply</a>',
                           APPLY, f'<iframe src="{bad}"></iframe>', bad, "8318509")

    def test_rejects_non_https_apply(self):
        with self.assertRaisesRegex(ValueError, "HTTPS_ORIGIN_REQUIRED"):
            same_job_chain(JOB, f'<a href="{APPLY}">Apply</a>',
                           APPLY.replace("https:", "http:"),
                           f'<iframe src="{ATS}"></iframe>', ATS, "8318509")

    def test_rejects_external_apply_host(self):
        rogue = APPLY.replace("stripe.com", "example.com")
        with self.assertRaisesRegex(ValueError, "ORIGIN_MISMATCH"):
            same_job_chain(JOB, f'<a href="{rogue}">Apply</a>',
                           rogue, f'<iframe src="{ATS}"></iframe>', ATS, "8318509")

    def test_malformed_https_authorities_cannot_be_corroborated(self):
        from cli.official_domain_preflight import _host
        for url in ("https:///careers/8318509", "https://", "https://@stripe.com/careers",
                    "https://bad host/careers", "https://bad_host/careers"):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "HTTPS_ORIGIN_REQUIRED"):
                _host(url)


if __name__ == "__main__":
    unittest.main()
