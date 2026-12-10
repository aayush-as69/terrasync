"""Deterministic English/Hindi triage acceptance fixtures."""
import unittest

import gemini_service as gemini


class TriageFixtures(unittest.TestCase):
    def test_bilingual_and_failure_cases(self):
        cases = (
            ("English", "The streetlight at the crossing has failed.", {}, True, True),
            ("Hindi", "चौराहे की स्ट्रीट लाइट बंद है।", {}, True, True),
            ("Hindi ambiguous", "यहाँ अंधेरा है।", {"confidence": 0.25}, False, True),
            ("English invalid department", "The lamp is broken.", {"department": "Unknown"}, False, False),
            ("English provider failure", "There is no light at the bus stop.", None, False, False),
            ("Hindi alternate duplicate", "बस स्टॉप की वही लाइट फिर बंद है।", {"duplicate_of": "TS-100"}, True, True),
            ("Invalid civic flag", "Change account settings", {"is_civic_issue": "false"}, False, False),
        )
        for name, summary, overrides, confident, valid in cases:
            with self.subTest(name=name):
                raw = {"category": "light", "severity": "med", "department": "Electrical",
                       "is_civic_issue": True, "summary": summary, "confidence": .88}
                if overrides is None:
                    result = gemini.AnalysisResult(status="failed")
                else:
                    raw.update(overrides)
                    try:
                        clean = gemini.validate(raw, {"light"}, {"Electrical"}, {"TS-100"})
                    except ValueError:
                        result = gemini.AnalysisResult(status="failed")
                    else:
                        result = gemini.AnalysisResult(status="done", **clean)
                self.assertEqual(result.status == "done", valid)
                self.assertEqual(gemini.decide(result, category_ids={"light"})["confident"], confident)
                if name == "Hindi alternate duplicate":
                    self.assertEqual(result.duplicate_code, "TS-100")

    def test_non_finite_or_boolean_confidence_is_never_trusted(self):
        for value in ("NaN", "inf", True):
            with self.subTest(value=value):
                result = gemini.validate({"category":"light","department":"Electrical","severity":"med",
                                          "confidence":value,"is_civic_issue":True,"summary":"Lamp outage"},
                                         {"light"},{"Electrical"},set())
                self.assertEqual(result["confidence"], 0)
