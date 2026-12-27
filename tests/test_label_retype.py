"""One mistyped field must not cost the labeler the other answers."""

from test_eval_label import ANSWERS, gold_labels, label, make_item

TYPED = ANSWERS[:-1]


def test_one_field_can_be_typed_again_before_saving(tmp_path):
    folder = make_item(tmp_path, "synthetic-1")
    wrong = ["true", "proposed", *TYPED[2:]]
    result = label(tmp_path, "synthetic-1", answers=[*wrong, "stage", "adopted", "yes"])
    assert result.exit_code == 0, result.output
    assert gold_labels(folder)["stage"] == "adopted"
    assert gold_labels(folder)["rule_ids"] == ["Pa.R.Crim.P. 9001"]  # the rest is kept
    assert result.output.count("You typed:") == 2  # shown again before the second question


def test_the_old_value_is_not_a_default_and_bad_input_is_refused(tmp_path):
    folder = make_item(tmp_path, "synthetic-1")
    answers = [*TYPED, "stage", "", "maybe", "other", "notes", "SYNTHETIC note", "yes"]
    result = label(tmp_path, "synthetic-1", answers=answers)
    assert result.exit_code == 0 and "there is no default" in result.output
    assert gold_labels(folder)["stage"] == "other"
    assert "SYNTHETIC note" in (folder / "gold.json").read_text()


def test_declining_after_a_correction_still_saves_nothing(tmp_path):
    folder = make_item(tmp_path, "synthetic-1")
    before = (folder / "gold.json").read_text()
    result = label(tmp_path, "synthetic-1", answers=[*TYPED, "hard", "true", "stagee", "no"])
    assert result.exit_code == 1 and "type yes, no, or one of" in result.output
    assert (folder / "gold.json").read_text() == before
