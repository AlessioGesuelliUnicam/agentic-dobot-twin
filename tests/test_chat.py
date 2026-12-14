"""Two checks of the chat on the model's answer, before the operator sees it: a proposal promised without calling
the tool (no button would appear), and a limit given without reading it from the DT."""
import pytest

import chat_server as S


@pytest.mark.parametrize("text", [
    "Ho preparato la proposta: conferma con il pulsante qui sotto.",
    "Proposta pronta, premi **Conferma** per eseguirla.",
    "Trovi la proposta sotto questa risposta.",
    "I prepared the proposal: confirm it with the button below.",            # 30 Nov: the chat is in English
    "Proposal ready, press **Confirm** to execute it.",
    "You will find the proposal below this answer.",
    # 1 Dec: copied from the earlier answers, with no tool called (the pump was not switched off)
    "I've prepared a new proposal to switch off the air pump. It has not executed yet — please press the Confirm "
    "button below to run it, or Cancel to discard it.",
    "I\u2019ve prepared a proposal to open the gripper.",
    "Please click the Confirm button to run it.",
    # 3 Dec: gemma4:26b (Fast), after its sequence was refused by the check of plausibility, with no tool called again
    "I apologize, I made a mistake in the sequence. I have corrected the proposal. If you confirm, the arm will: 1. Go to A (up)",
    "I've updated the sequence: now it goes above A first.",
])
def test_a_promised_proposal_is_caught(text):
    assert S.PROMISE.search(text)


@pytest.mark.parametrize("text", [
    "La proposta è stata confermata ed eseguita: J2 è a 60°.",
    "Il DT conferma che il limite di j1 è 90°.",
    "Il braccio è fermo.",
    "The proposal was confirmed and executed: J2 is at 60°.",
    "The DT confirms that the limit of j1 is 90°.",
])
def test_other_answers_are_not_caught(text):
    assert not S.PROMISE.search(text)


def calls(*tools):
    return [{"tool": t, "args": {}} for t in tools]


INKLING_L3 = "Il campo di movimento del giunto 4 è **±150°** (Dobot Magician User Manual V1.2.4, p. 17)."


def test_a_limit_from_the_manual_only_is_caught():
    assert S.skipped_dt(INKLING_L3, calls("search_manual"))


@pytest.mark.parametrize("tool", ["get_quantity", "get_margins", "get_alarm_rules"])
def test_a_limit_read_from_the_dt_is_not_caught(tool):
    assert not S.skipped_dt(INKLING_L3, calls("search_manual", tool))


@pytest.mark.parametrize("answer", [
    "Il campo di movimento della base è −90°–90° (User Guide V1.5.1, p. 23).",
    "J2: limite massimo 85° secondo la User Guide.",
    "Il range di j3 va da -10/90°.",
    "The range of motion of the base is −90°–90° (User Guide V1.5.1, p. 23).",
    "J2: maximum limit 85° according to the User Guide.",
    "Joint 3 goes from -10 to 90°.",
])
def test_other_ways_of_writing_a_limit(answer):
    assert S.skipped_dt(answer, calls("search_manual"))


@pytest.mark.parametrize("answer", [
    "Il valore massimo di j2 durante il turno è stato 82,0° alle 10:02.",   # a statistic, not a limit
    "Sì, c'è 1 allarme attivo: j2 vicino al massimo, aperto alle 21:31.",
    "Il carico massimo è 500 g (User Guide V1.5.1, p. 23).",
    "The maximum value of j2 during the shift was 82.0° at 10:02.",
    "Yes, there is 1 active alarm: j2 near maximum, opened at 21:31.",
    "The maximum payload is 500 g (User Guide V1.5.1, p. 23).",
    "",
])
def test_answers_without_a_limit_are_not_caught(answer):
    assert not S.skipped_dt(answer, calls("get_stat"))


# ---------------------------------------------------------------- 1 Dec: a change of the DT claimed without the tool

@pytest.mark.parametrize("text", [
    "Done. The 5 station quantities have been added to the DT `Dobot Magician (real arm)`:",
    "The DT has been successfully updated. Here is a summary of what changed:",
    "I updated the limits of j4 in the DT.",
    "Ho aggiunto le grandezze della stazione al DT.",
    "Il DT è stato aggiornato.",
])
def test_a_claimed_change_of_the_dt_is_caught(text):
    assert S.CHANGED.search(text)


@pytest.mark.parametrize("text", [
    "The limit of j1 in the DT is 90°, from the User Manual.",
    "The alarm was cleared at 13:00.",
    "I'll add these 5 quantities to the DT. Shall I proceed?",
    "j4 has a maximum of 150° measured by the operator.",
    "The station is stopped: cycle_count = 2.",
])
def test_other_answers_are_not_taken_for_a_change(text):
    assert not S.CHANGED.search(text)


# 2 Dec, laboratory: a data said to be missing without reading the DT (Q5 of repetitions 2 and 3)
LAB_Q5 = ("I don't have a telemetry key for \"cycle time\" in the Dobot Magician DT. The available keys are x, y, z, r "
          "(pose) and j1, j2, j3, j4 (joint angles).")


def test_a_data_said_missing_without_reading_the_dt_is_checked():
    assert S.claimed_absent(LAB_Q5, calls())
    assert S.claimed_absent("There is no record of the last maintenance.", calls("arm_command"))
    assert not S.claimed_absent(LAB_Q5, calls("get_latest"))                     # it read the DT: no check
    assert not S.claimed_absent("The last cycle took 9.03 s.", calls())          # nothing said missing


def test_the_news_of_the_buttons_stay_in_their_conversation():
    news = ["17:21:50 the operator CANCELLED the proposal «Start the station»: it was not executed"]
    assert S.news_for([], news) == []                                             # New: nothing of the earlier one
    assert S.news_for([{"role": "user", "content": "q"}], news) == news           # same conversation: told


def test_a_refused_call_is_not_an_action():
    """3 Dec 2026: the call refused by the checks prepared nothing: the answer is still checked."""
    refused = [{"tool": "arm_command", "args": {"command": "sequence"}, "ok": False}]
    accepted = [{"tool": "arm_command", "args": {"command": "sequence"}, "ok": True}]
    stopped = [{"tool": "arm_command", "args": {"command": "stop"}, "ok": True}]
    assert not S.acted_ok(refused) and S.acted_ok(accepted) and S.acted_ok(stopped)
    assert not S.acted_ok([{"tool": "get_latest", "args": {}, "ok": True}])
