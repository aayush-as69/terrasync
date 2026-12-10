import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from locations import matching_wards


class IncidentBoundariesTest(unittest.TestCase):
    def test_verified_coordinates_can_match_zero_one_or_two_wards(self):
        def polygon(ward, x):
            return {"type":"Feature","properties":{"ward_id":ward},"geometry":{
                "type":"Polygon","coordinates":[[[x,10],[x+2,10],[x+2,12],[x,12],[x,10]]]
            }}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.geojson"
            path.write_text(json.dumps({"type":"FeatureCollection","features":[polygon(1,15),polygon(2,17)]}))
            with patch.dict(os.environ, {"WARD_BOUNDARIES_FILE": str(path)}):
                self.assertEqual(matching_wards(11, 16), {1})
                self.assertEqual(matching_wards(11, 17), {1,2})
                self.assertEqual(matching_wards(11, 26), set())
                self.assertIsNone(matching_wards(None, None))
