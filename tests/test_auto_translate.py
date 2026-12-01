"""The generated English overlay must never make the catalog worse.

Everything here guards one of three ways that could happen: rewriting the half
of a name that has to stay verbatim, overwriting a human correction, or
attaching one add-on's text to another add-on's name.
"""

import json
import os
import tempfile
import unittest
from unittest import mock

import auto_translate
import mirror


def addon(addon_id, name, description="A clock."):
    return {"addonId": addon_id, "displayName": name, "description": description}


class AnswerValidationTests(unittest.TestCase):
    def test_a_verbatim_original_is_accepted(self):
        self.assertTrue(auto_translate.answer_is_usable(
            "displayName", "Betimleyici (Descriptor)",
            "Descriptor, AKA Betimleyici",
        ))

    def test_a_tidied_original_is_rejected(self):
        # "Texto para telegram" respaced into "TextoParaTelegram" matches
        # nothing the user could have seen anywhere else.
        self.assertFalse(auto_translate.answer_is_usable(
            "displayName", "Texto para telegram",
            "Text for Telegram, AKA TextoParaTelegram",
        ))

    def test_an_empty_original_is_rejected(self):
        self.assertFalse(auto_translate.answer_is_usable(
            "displayName", "Betimleyici", "Descriptor, AKA ",
        ))

    def test_an_answer_without_aka_is_not_second_guessed(self):
        self.assertTrue(auto_translate.answer_is_usable(
            "description", "Un texto en espanol", "A text in Spanish",
        ))


class CandidateSelectionTests(unittest.TestCase):
    def test_a_parenthetical_name_is_a_candidate(self):
        self.assertEqual(
            {"displayName": "Betimleyici (Descriptor)"},
            auto_translate.parenthetical_names(
                addon("betimleyici", "Betimleyici (Descriptor)")),
        )

    def test_a_name_already_carrying_aka_is_settled(self):
        self.assertEqual(
            {},
            auto_translate.parenthetical_names(
                addon("x", "Descriptor, AKA Betimleyici")),
        )

    def test_a_plain_name_is_not_a_candidate(self):
        self.assertEqual(
            {}, auto_translate.parenthetical_names(addon("x", "Cursor Locator")))

    def test_english_text_is_not_sent_for_translation(self):
        self.assertEqual(
            {},
            auto_translate.needs_english(
                addon("x", "Cursor Locator",
                      "Reports the caret position in the current line.")),
        )

    def test_non_english_prose_is_sent(self):
        fields = auto_translate.needs_english(
            addon("x", "Cursor Locator",
                  "Complemento para descargar audio y video accesible con NVDA."))
        self.assertIn("description", fields)

    def test_work_is_keyed_by_source_text_not_by_addon(self):
        # The same summary reaches the mirror from several catalogs under
        # different ids; it must only ever be paid for once.
        entries = [
            addon("a", "Monitor del Sistema", "Monitor del Sistema de NVDA."),
            addon("b", "Monitor del Sistema", "Monitor del Sistema de NVDA."),
        ]
        work = auto_translate.collect_work(entries, {})
        self.assertEqual(len(work), len(set(work)))
        self.assertLessEqual(len(work), 2)

    def test_cached_work_is_not_collected_again(self):
        entries = [addon("a", "Monitor del Sistema")]
        first = auto_translate.collect_work(entries, {})
        cache = {key: "System Monitor" for key in first}
        self.assertEqual({}, auto_translate.collect_work(entries, cache))


class OverlayTests(unittest.TestCase):
    def test_an_unchanged_answer_produces_no_overlay_entry(self):
        # "DECtalk (DECtalk speech synthesizer)" -> "DECtalk" is a change;
        # "Cursor Locator" -> "Cursor Locator" is not, and must not be written.
        entries = [addon("x", "Cursor Locator", "Reports the caret position.")]
        cache = {
            auto_translate._cache_key("displayName", "Cursor Locator"):
                "Cursor Locator",
        }
        self.assertEqual({}, auto_translate.build_overlay(entries, cache))

    def test_a_translated_name_lands_under_summary(self):
        # The store's field is displayName; the overlay's is summary.
        entries = [addon("betimleyici", "Betimleyici (Descriptor)")]
        cache = {
            auto_translate._cache_key(
                "displayName", "Betimleyici (Descriptor)"):
                "Descriptor, AKA Betimleyici",
        }
        self.assertEqual(
            {"betimleyici": {"summary": "Descriptor, AKA Betimleyici"}},
            auto_translate.build_overlay(entries, cache),
        )

    def test_an_answer_that_mangled_the_original_is_not_published(self):
        entries = [addon("x", "Texto para telegram")]
        cache = {
            auto_translate._cache_key("displayName", "Texto para telegram"):
                "Text for Telegram, AKA TextoParaTelegram",
        }
        self.assertEqual({}, auto_translate.build_overlay(entries, cache))


class ReadableNameTests(unittest.TestCase):
    """A name that is only its joined-up add-on ID gets word breaks."""

    def test_joined_ids_split_and_brands_stay_whole(self):
        for name, expected in (("2FAGenerator", "2FA Generator"),
                               ("NVDABackupManager", "NVDA Backup Manager"),
                               ("YouTubeTranscripts", "YouTube Transcripts"),
                               ("TalkBackSoundEffectForNVDA", "TalkBack Sound Effect For NVDA"),
                               ("appOn", "App On"), ("Speech_Resumer", "Speech Resumer"),
                               ("RHVoice", ""), ("foobar2000", ""), ("clock", "")):
            with self.subTest(name=name):
                self.assertEqual(expected, auto_translate.readable_name(name, name))
        # A real name, even a joined one, is the author's choice.
        self.assertEqual("", auto_translate.readable_name("ClockPro", "clockPlus"))

    def test_a_real_name_on_any_channel_keeps_every_name(self):
        rows = [dict(addon("easyNavigation", "easyNavigation"), channel="dev"),
                dict(addon("easyNavigation", "Easy navigation"), channel="stable")]
        self.assertEqual({}, auto_translate.build_overlay(rows, {}))

    def test_a_capitalised_hand_written_id_also_yields(self):
        self.assertTrue(mirror._spaced_id_wins(
            "addonUpdater", {"summary": "AddonUpdater"}, {"summary": "Addon Updater"}))

    def test_control_characters_never_reach_the_catalog(self):
        self.assertEqual("Thunderbird+G5", mirror.clean_text("Thunderbird+G5\x03"))
        self.assertEqual("a\nb", mirror.clean_text("a\nb"))

    def test_a_cached_answer_that_is_the_bare_id_is_spaced_too(self):
        original = "АбсолютТранслейт"
        cache = {auto_translate._cache_key("displayName", original): "AbsoluteTranslate"}
        self.assertEqual({"AbsoluteTranslate": {"summary": "Absolute Translate"}},
                         auto_translate.build_overlay([addon("AbsoluteTranslate", original)], cache))

    def test_a_hand_written_bare_id_yields_to_its_spaced_form(self):
        with tempfile.TemporaryDirectory() as directory:
            human = os.path.join(directory, "translations.json")
            auto = os.path.join(directory, "autoTranslations.json")
            with open(human, "w", encoding="utf-8") as f:
                json.dump({"AbsoluteTranslate": {"summary": "AbsoluteTranslate", "description": "Mine."},
                           "Clock": {"summary": "Clock Pro"}}, f)
            with open(auto, "w", encoding="utf-8") as f:
                json.dump({"translations": {"AbsoluteTranslate": {"summary": "Absolute Translate"},
                                            "Clock": {"summary": "C Lock"}}}, f)
            merged = mirror.load_translations(human, auto)
            self.assertEqual({"summary": "Absolute Translate", "description": "Mine."},
                             merged["AbsoluteTranslate"])
            self.assertEqual("Clock Pro", merged["Clock"]["summary"])
            # Recorded as overlay-only, so the next build sees the original.
            self.assertEqual({"summary"}, mirror.auto_only_fields(human, auto)["AbsoluteTranslate"])

    def test_the_spaced_name_survives_the_next_build(self):
        overlay = auto_translate.build_overlay([addon("2FAGenerator", "2FAGenerator")], {})
        self.assertEqual({"2FAGenerator": {"summary": "2FA Generator"}}, overlay)
        # Next build publishes the spaced name and records the original.
        restored = auto_translate.with_original_text(
            [addon("2FAGenerator", "2FA Generator")], {"2FAGenerator": {"displayName": "2FAGenerator"}})
        self.assertEqual(overlay, auto_translate.build_overlay(restored, {}))


class RepeatBuildTests(unittest.TestCase):
    """A translated add-on stays translated, and is not sent again."""

    def test_the_overlay_survives_a_build_that_already_applied_it(self):
        # The built catalog carries last build's English. Judged on that, the
        # add-on looked finished and fell out of the overlay, so every other
        # build published the original again.
        original = "Monitor del Sistema"
        cache = {auto_translate._cache_key("displayName", original):
                 "System Monitor"}
        published = [addon("sysmon", "System Monitor",
                           "Reports the caret position.")]
        sources = {"sysmon": {"displayName": original}}

        restored = auto_translate.with_original_text(published, sources)
        self.assertEqual({}, auto_translate.collect_work(restored, cache))
        self.assertEqual(
            {"sysmon": {"summary": "System Monitor"}},
            auto_translate.build_overlay(restored, cache),
        )

    def test_changed_original_text_is_translated_again(self):
        cache = {auto_translate._cache_key("displayName", "Monitor del Sistema"):
                 "System Monitor"}
        published = [addon("sysmon", "System Monitor")]
        sources = {"sysmon": {"displayName": "Monitor del Sistema Plus"}}
        work = auto_translate.collect_work(
            auto_translate.with_original_text(published, sources), cache)
        self.assertEqual(["Monitor del Sistema Plus"],
                         [item["text"] for item in work.values()])

    def test_the_restore_does_not_modify_the_catalog_it_was_given(self):
        published = [addon("sysmon", "System Monitor")]
        auto_translate.with_original_text(
            published, {"sysmon": {"displayName": "Monitor del Sistema"}})
        self.assertEqual("System Monitor", published[0]["displayName"])

    def test_collect_work_lists_everything_still_needing_english(self):
        entries = [addon("a", "Monitor del Sistema"),
                   addon("b", "Monitor del Sistema Plus")]
        work = auto_translate.collect_work(entries, {})
        self.assertEqual(2, len(work))
        texts = sorted(item["text"] for item in work.values())
        self.assertEqual(["Monitor del Sistema", "Monitor del Sistema Plus"], texts)

    def test_a_cached_answer_is_not_asked_for_again(self):
        entries = [addon("a", "Monitor del Sistema"),
                   addon("b", "Monitor del Sistema Plus")]
        cache = {}
        work = auto_translate.collect_work(entries, cache)
        first = next(iter(work))
        cache[first] = "System Monitor"
        remaining = auto_translate.collect_work(entries, cache)
        self.assertEqual(1, len(remaining))
        self.assertNotIn(first, remaining)


class RetiredProviderTests(unittest.TestCase):
    """The provider is gone: translate() only reports the maintainer's queue."""

    def test_translate_reports_the_queue_and_changes_nothing(self):
        entries = [addon("x", "Monitor del Sistema")]
        cache = {}
        self.assertEqual(0, auto_translate.translate(entries, cache))
        self.assertEqual({}, cache)

    def test_translate_is_quiet_when_nothing_needs_english(self):
        entries = [addon("x", "System Monitor")]
        self.assertEqual(
            0, auto_translate.translate(entries, {}))

    def test_translate_accepts_a_legacy_budget_argument(self):
        entries = [addon("x", "Monitor del Sistema")]
        self.assertEqual(
            0, auto_translate.translate(entries, {}, budget=10))


class OverlayMergeTests(unittest.TestCase):
    """mirror.load_translations puts the human file above the generated one."""

    def test_a_human_summary_is_never_replaced_by_the_model(self):
        with tempfile.TemporaryDirectory() as directory:
            human = os.path.join(directory, "translations.json")
            auto = os.path.join(directory, "autoTranslations.json")
            with open(human, "w", encoding="utf-8") as handle:
                json.dump({"translations": {"x": {"summary": "Human Name"}}}, handle)
            with open(auto, "w", encoding="utf-8") as handle:
                json.dump({"translations": {"x": {"summary": "Model Name"}}}, handle)
            merged = mirror.load_translations(human, auto)
        self.assertEqual("Human Name", merged["x"]["summary"])

    def test_the_merge_is_per_field_not_per_addon(self):
        # Correcting only a summary must not throw away a generated
        # description that was fine.
        with tempfile.TemporaryDirectory() as directory:
            human = os.path.join(directory, "translations.json")
            auto = os.path.join(directory, "autoTranslations.json")
            with open(human, "w", encoding="utf-8") as handle:
                json.dump({"translations": {"x": {"summary": "Human Name"}}}, handle)
            with open(auto, "w", encoding="utf-8") as handle:
                json.dump({"translations": {
                    "x": {"summary": "Model Name", "description": "Model text."}
                }}, handle)
            merged = mirror.load_translations(human, auto)
        self.assertEqual("Human Name", merged["x"]["summary"])
        self.assertEqual("Model text.", merged["x"]["description"])

    def test_a_missing_generated_overlay_is_harmless(self):
        with tempfile.TemporaryDirectory() as directory:
            human = os.path.join(directory, "translations.json")
            with open(human, "w", encoding="utf-8") as handle:
                json.dump({"translations": {"x": {"summary": "Human Name"}}}, handle)
            merged = mirror.load_translations(
                human, os.path.join(directory, "nope.json"))
        self.assertEqual("Human Name", merged["x"]["summary"])

    def test_only_fields_the_human_file_leaves_alone_are_auto_only(self):
        with tempfile.TemporaryDirectory() as directory:
            human = os.path.join(directory, "translations.json")
            auto = os.path.join(directory, "autoTranslations.json")
            with open(human, "w", encoding="utf-8") as handle:
                json.dump({"translations": {"x": {"summary": "Human Name"}}}, handle)
            with open(auto, "w", encoding="utf-8") as handle:
                json.dump({"translations": {
                    "x": {"summary": "Model Name", "description": "Model text."},
                    "y": {"summary": "Other"},
                }}, handle)
            self.assertEqual(
                {"x": {"description"}, "y": {"summary"}},
                mirror.auto_only_fields(human, auto),
            )

    def test_the_build_records_text_the_generated_overlay_replaced(self):
        entry = {"name": "sysmon", "summary": "Monitor del Sistema",
                 "description": "Texto original.", "changelog": ""}
        with mock.patch.object(mirror, "TRANSLATIONS", {
                "sysmon": {"summary": "System Monitor",
                           "description": "Human text."}}), \
                mock.patch.object(mirror, "AUTO_ONLY_FIELDS",
                                  {"sysmon": {"summary"}}), \
                mock.patch.object(mirror, "AUTO_TRANSLATION_SOURCES", {}):
            replaced = mirror._translate_entry(entry)
            mirror._record_auto_source(entry, "sysmon", replaced)
            sources = dict(mirror.AUTO_TRANSLATION_SOURCES)
        self.assertEqual({"summary": "Monitor del Sistema"}, replaced)
        self.assertEqual("System Monitor", entry["summary"])
        self.assertEqual(
            {"sysmon": {"displayName": "Monitor del Sistema"}}, sources)

    def test_both_missing_yields_an_empty_overlay(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual({}, mirror.load_translations(
                os.path.join(directory, "a.json"),
                os.path.join(directory, "b.json"),
            ))


if __name__ == "__main__":
    unittest.main()
