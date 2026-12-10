from unittest import TestCase

from channels_dvr.pass_editor_draft import FIELDS, PassDraft


class PassDraftTests(TestCase):
    def test_one_mutation_preserves_every_other_field_and_value_shape(self):
        source = {'ID': '8', 'EQ': {'TeamIDs': 'T2', 'CustomUnknown': [1, None]},
                  'GT': None, 'KeepOnly': 'weird-future', 'KeepNum': 99, 'UnknownField': {'k': True}}
        draft = PassDraft.read(source)
        edited = draft.condition('IN', 'Time', ['Friday 8:00pm', 'Saturday 6:30pm'])
        self.assertEqual(draft.payload(), source)
        self.assertEqual(edited.payload(), source | {'IN': {'Time': ['Friday 8:00pm', 'Saturday 6:30pm']}})
        self.assertEqual(edited.options(Name='New name').payload(), edited.payload() | {'Name': 'New name'})

    def test_no_coercion_of_numeric_web_conditions_or_false_zero(self):
        draft = PassDraft.read({'EQ': {}})
        with self.assertRaises(ValueError):
            draft.condition('EQ', 'EpisodeNumber', '2')
        with self.assertRaises(ValueError):
            draft.condition('EQ', 'SeasonNumber', False)
        self.assertTrue(draft.condition('EQ', 'SeasonNumber', 0).has_condition())
        with self.assertRaises(ValueError):
            draft.condition('EQ', 'Time', 'Friday 8:00pm')
        self.assertEqual(draft.condition('LT', 'Duration', '3600').payload()['LT']['Duration'], '3600')
        self.assertEqual(len(FIELDS), 17)

    def test_retention_padding_and_empty_rule(self):
        draft = PassDraft.read({'EQ': {'Tags': 'New'}, 'NE': None})
        self.assertFalse(draft.condition('EQ', 'Tags', None).has_condition())
        self.assertIs(draft.condition('NE', 'Tags', None), draft)
        self.assertTrue(draft.has_condition())
        with self.assertRaises(ValueError):
            draft.options(KeepOnly='last', KeepNum=0)
        with self.assertRaises(ValueError):
            draft.options(Limit=False)
        configured = draft.options(KeepOnly='unwatched', KeepNum=5, PaddingStart=-300,
                                   PaddingEnd=900, Rerecord=True, Limit=50).payload()
        self.assertEqual((configured['PaddingStart'], configured['PaddingEnd']), (-300, 900))
