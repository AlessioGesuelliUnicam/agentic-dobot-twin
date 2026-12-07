"""The operator's answers in the chat become values with fixed rules, not with an LLM: an unclear answer is asked
again instead of being guessed."""
import pytest

from build_job import interpret

OK = [
    # unit
    ("unit", "sì, in gradi", "Qual è l'unità di j1?", "°"),
    ("unit", "sì", "L'unità di j1 è in gradi (°)?", "°"),
    ("unit", "mm", "Qual è l'unità di x?", "mm"),
    ("unit", "gradi", "Qual è l'unità di r?", "°"),
    ("unit", "mm/s", "Qual è l'unità della velocità?", "mm/s"),
    ("unit", "Non lo so: dipende dalla versione", "Qual è l'unità di x?", "I don't know"),
    ("unit", "no", "Conosci l'unità di r? Se no, la lascio vuota.", "I don't know"),
    ("unit", "", "Qual è l'unità di x?", "I don't know"),
    # limits
    ("max", "±150", "Qual è il massimo di j4?", "150"),
    ("min", "±150", "Qual è il minimo di j4?", "-150"),
    ("min", "-135 135", "Qual è il minimo di j4?", "-135"),
    ("max", "90", "Qual è il massimo di j4?", "90"),
    ("min", "2,5: nel PDF la cella è unita su due colonne, 2 ... 10 è l'altra", "Qual è il minimo?", "2.5"),
    ("max", "sì", "Il massimo di j4 è 150° (User Manual V1.2.4, p. 17)?", "150"),   # not the page, not the version
    ("max", "sì", "Il massimo di j4 è 90°?", "90"),                                 # not the 4 of j4
    ("max", "no", "Conosci il massimo di j4? Se no, lo lascio vuoto.", "I don't know"),
    ("max", "non so", "Qual è il massimo di j4?", "I don't know"),
    ("max", "boh", "Qual è il massimo di j4?", "I don't know"),
    # 30 Nov: the chat is in English
    ("unit", "yes, in degrees", "What is the unit of j1?", "°"),
    ("unit", "yes", "Is the unit of j1 degrees (°)?", "°"),
    ("unit", "degrees", "What is the unit of r?", "°"),
    ("unit", "I don't know: it depends on the version", "What is the unit of x?", "I don't know"),
    ("unit", "no", "Do you know the unit of r? If not, I leave it empty.", "I don't know"),
    ("max", "yes", "Is the maximum of j4 150° (User Manual V1.2.4, p. 17)?", "150"),
    ("max", "correct", "Is the maximum of j4 90°?", "90"),
    ("max", "no idea", "What is the maximum of j4?", "I don't know"),
    ("min", "-135 to 135", "What is the minimum of j4?", "-135"),
    # 1 Dec: a "yes" to the sentence with the question mark, when the context repeats other numbers
    ("min", "yes", "You mentioned J4 limits of -150 to 150 degrees, measured today on the real arm with DobotLab "
                   "(firmware 3.7.0). Is the minimum of j4 -150?", "-150"),
    ("max", "yes", "For cycle_time_s (duration of the last completed cycle, in seconds), you stated a maximum of 15 "
                   "seconds. Is the maximum of cycle_time_s 15 seconds?", "15"),
    # 1 Dec: a quantity without unit
    ("unit", "no unit", "Does gripper have a unit, or is it dimensionless (no unit)?", "dimensionless"),
    ("unit", "none", "Does pump have a unit?", "dimensionless"),
    ("unit", "dimensionless", "Does pump have a unit?", "dimensionless"),
    ("unit", "senza unità", "Qual è l'unità di gripper?", "dimensionless"),
    # 2 Dec: a "yes" to a question that proposes no unit
    ("unit", "yes", "Is the unit of gripper_grips: no unit (dimensionless)?", "dimensionless"),
]


@pytest.mark.parametrize("field, answer, question, value", OK)
def test_clear_answers_become_values(field, answer, question, value):
    assert interpret(field, answer, question) == (value, None)


ASK_AGAIN = [
    ("unit", "sì", "L'unità di x è mm o gradi?"),          # two units proposed: which one?
    ("unit", "mm o gradi", "Qual è l'unità di x?"),
    ("unit", "no", "L'unità di x è mm?"),                   # no, but then which one?
    ("max", "sì", "Il massimo di j4 è 135° o 150°?"),
    ("unit", "yes", "Is the unit of x mm or degrees?"),
    ("max", "yes", "Is the maximum of j4 135° or 150°?"),
    ("max", "sì", "Qual è il massimo di j4?"),              # nothing to confirm
    ("max", "no", "Il massimo di j4 è 150°?"),
    ("max", "135, 150 o 90", "Qual è il massimo di j4?"),
    ("max", "dipende dalla versione del braccio", "Qual è il massimo di j4?"),
    ("max", "yes", "You said 135 in the guide and 150 in the manual. Is the maximum 135 or 150?"),   # still two
]


@pytest.mark.parametrize("field, answer, question", ASK_AGAIN)
def test_unclear_answers_are_asked_again(field, answer, question):
    value, message = interpret(field, answer, question)
    assert value is None and message


# 26 Nov: page numbers and versions in the answer are not values
@pytest.mark.parametrize("field, answer, value", [
    ("max", "10 bar, catalogo p. 52", "10"),
    ("min", "2,5 (p. 52)", "2.5"),
    ("max", "85, User Manual pag. 97", "85"),
    ("min", "-10 come da V1.5.1", "-10"),
    ("min", "-135, dalla User Guide V1.5.1, pp. 22-23", "-135"),
])
def test_pages_and_versions_in_the_answer_are_ignored(field, answer, value):
    assert interpret(field, answer, "Qual è il valore?") == (value, None)


def test_an_answer_with_only_a_page_is_asked_again():
    value, message = interpret("max", "pagina 23", "Qual è il massimo di j2?")
    assert value is None and message
