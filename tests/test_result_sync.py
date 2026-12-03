import unittest

from scripts.sync_results import normalize


class ResultSyncTests(unittest.TestCase):
    def test_only_confirmed_boolean_winners_with_full_identity_are_accepted(self):
        row = dict(match_id=7, leagueid=1, radiant_team_id=2, dire_team_id=3, radiant_win=False)
        self.assertIs(normalize(row)['radiant_win'], False)
        for field in row:
            invalid = {**row, field: None}
            self.assertIsNone(normalize(invalid))
        self.assertIsNone(normalize({**row, 'radiant_win': 'false'}))
        self.assertIsNone(normalize({**row, 'leagueid': True}))
