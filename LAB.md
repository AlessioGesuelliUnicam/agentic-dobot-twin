# Laboratory tests with the physical Dobot Magician

Notes from the laboratory sessions of December 2026 (what was really needed). All the commands from the folder of the project:

    cd kit_dobot
    source .venv/bin/activate

## The arm of the laboratory
- Dobot Magician DT-MG-4R005-02E (Basic), firmware 3.7.0, USB chip CP2102: port
  `/dev/cu.usbserial-0001`, no driver to install.
- Mounted: servo (J4) on GP3 of the forearm, pneumatic gripper kit, pump on SW1 (power) and GP1 (signal) on the back
  of the base. Connect or disconnect peripherals only with the arm switched off (User Guide p. 2).
- Offset of the gripper: x 59.7 mm (DobotLab sets it when the gripper is chosen as end effector; it stays in the firmware): x, y, z
  are the tip of the gripper. Home saved in the arm: x 209.7, y 0, z 100 (about J2 3°, J3 14°), not 0/45/45/0.
- Measured limits: J4 -150/+150 (by hand and PTP, no alarm). The arm stretched far out (J3 below 0 with J2 above 50)
  goes into the alarm "parallelogram positive limitation" (0x48, red LED): the "up" points must keep J3 positive.

## Switching on
1. Forearm and rear arm at about 45°, power button: yellow LED, beep, green (about 7 s).
2. **Red** LED: limit position or alarm. Hold the unlock button on the forearm, move the arm, release it; then (bridge
   stopped) `python bridge/read_alarms.py` (tells which alarm) and `python bridge/read_alarms.py --reset`.
3. **Steady blue** LED: offline mode. A Home from DobotLab brought it back to green.
4. Switching off: with the LED green, power button; the forearm comes down by itself: hands away.

## DobotLab (needed only for measurements by hand and comparisons)
- The DobotLink of the App Store does not open the serial port (sandbox without the permission `device.serial`,
  error 122). A copy without the sandbox is used, made once:

      cp -R /Applications/DobotLink.app ~/Desktop/DobotLink_lab.app
      codesign --force --deep --sign - ~/Desktop/DobotLink_lab.app
      open ~/Desktop/DobotLink_lab.app

- DobotLab: https://dobotlab.dobot.cc/, "Teaching and Playback Lab", Connect. The menu "End effector setting" adds a
  step to the program, it does not command the gripper at once.
- The port is used by one program at a time: before DobotLab, **Stop bridge** in the chat; after it, **Disconnect**.

## Starting the system
1. `python -m pytest tests -q` (all passed), then `bash start.sh` (Ollama, Docker, ThingsBoard, the chat and the service
   that starts the bridge).
2. Dashboard "Dobot Magician - assistant"; in the DT menu: "Dobot Magician (real arm)".
3. **Start bridge** in the chat: green dot. Orange = the code of the bridge changed: Stop bridge and Start bridge.
4. After a change: chat `docker compose restart chat`; widgets `python chat/install_widgets.py`; service of the
   bridge `pkill -f bridge/bridge_service.py && bash start.sh` (Stop bridge first).

## What is done from the chat
- Stop (button or "stop"): stops a movement, the station or a sequence and switches the pump off. No confirmation.
- Without the model and without confirmation: **Go** to a pose (Points tab; "down" passes through "up"), **Open / Close**
  of the gripper (at the top of Chat, Points and Steps). The checks of the limits stay. ■ in the text box stops an answer.
- With a proposal and Confirm: homing, one joint to an angle, the gripper (open switches the pump off by itself after
  0.8 s), a transfer between two points ("move the object from A to B"), the station ("run the station between A and B
  for 4 cycles", alternating, also "at 10% speed"; without the gripper: "movements only, without the gripper"), a
  sequence of several actions in one message (one confirmation).
- Checks: inside the limits of the DT (limit included); between threshold and limit an orange proposal with a warning;
  beyond the limit, or without limits in the DT, refused. The bridge checks its own limits again. Impossible sequences
  (gripper at an "up" pose, going down without passing above, a grip where the object is not) go back to the model as
  an error.
- Tabs: **Points** (named points: current pose or values typed by hand, coloured against the DT), **Steps** (steps of the
  running job), **Alarms** (thresholds that can be changed, with the source "operator").
- Maintenance: the bridge counts the grips of the gripper (`gripper_grips`, in `bridge/maintenance_<device>.json`);
  "I did the maintenance of the gripper, record it" proposes the reset (Confirm). The arm does not move.
- The DT does not know the physical limits that depend on several joints or on the surroundings: the parallelogram (J3
  low with J2 high, alarm 0x48) and the table (J2 beyond 70° with the points of the day). In those cases: red LED, Stop,
  unlock by hand.

## Tests already done (1 December)
Connection and comparison of the pose (3/3 equal), firmware, Home, Stop, J1, J4 refused and then measured and added to
the DT, alarm zone with a warning, gripper, station A/B, quantities of the station in the DT, parallelogram alarm,
sequences. On 2 December: slow-cycle alarm (5% and 20%), speed, round-trip plan (script), 13 questions during the station
(script, 4 series), alarm of a joint (point C), maintenance. Details in the DIARIO; logs in
`../kit_dobot_materiale/risultati/laboratorio_2dic/`.

## To bring home
Logs in `results/` (chat_log.jsonl, actions.jsonl, bridge_log.txt), photos, screenshots; copy them to
`../kit_dobot_materiale/risultati/laboratorio_<date>/`.
