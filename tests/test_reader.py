"""Only the visible answer changes. The model and the user's words stay intact."""
from AppKit import NSApplication, NSFontAttributeName, NSParagraphStyleAttributeName

import character
import transcript_view as view


def render(reply):
    NSApplication.sharedApplication()
    return view.build_attributed([dict(kind="reply", text=reply, done=True)])


def attribute(value, word, key):
    index = value.string().rangeOfString_(word).location
    return value.attribute_atIndex_effectiveRange_(key, index, None)[0]


def test_dock_answer_is_selectable_prose_with_native_emphasis():
    result = render("I'd remove one shortcut.\n\n**Old icons**\n"
                    "- **Draw Things** — the app is gone.\n"
                    "- **OrcaSlicer** — check `/Volumes/OrcaSlicer` first.")
    text = str(result.string())
    assert "**" not in text and "`" not in text and " — " not in text
    assert "Draw Things" in text and "/Volumes/OrcaSlicer" in text
    assert "\n-" not in text and "\n\n" not in text
    body = attribute(result, "shortcut", NSFontAttributeName)
    assert not body.isFixedPitch() and body.pointSize() >= 13
    assert attribute(result, "Old icons", NSFontAttributeName) != body
    assert attribute(result, "/Volumes/", NSFontAttributeName).isFixedPitch()
    indent = attribute(result, "OrcaSlicer", NSParagraphStyleAttributeName)
    assert indent.firstLineHeadIndent() >= view.PAD + view.LABEL_W


def test_source_code_arguments_urls_hyphenated_names_and_questions_survive():
    raw = "```python\nvalue = 2 ** 3\n# keep me\n    -1\n```\nTry `ls -la --color` and https://a-b.org/c-d."
    text = str(render(raw).string())
    for item in ("2 ** 3", "# keep me", "    -1", "ls -la --color", "https://a-b.org/c-d"):
        assert item in text
    assert "```" not in text
    question = "**literal** — `ls`"
    assert question in str(view.build_attributed([dict(kind="user", text=question)]).string())


def test_dense_prose_breaks_at_sentences_without_truncating_the_end():
    sentence = "The original app is still on the disk, so the shortcut can go."
    text = str(render(" ".join([sentence] * 8)).string())
    assert text.count(sentence) == 8
    assert text.strip().count("\n") >= 1


def test_companion_style_survives_mode_changes():
    for normal in (True, False):
        block = character.with_character("Welcome", provider="ollama", model="model", chat_only=normal)
        assert "short paragraphs" in block and "Markdown" in block
        assert "remember" in block
