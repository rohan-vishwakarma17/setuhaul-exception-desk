"""Deterministic conversation scripts (mode REPLAY). Only the model's words and tool choices are scripted;
every tool runs for real against the database and the booking service. Used by tests and by
scripts/run_conversations.py to produce labelled replay transcripts. Never presented as live model runs."""

SHP1006 = {
    "fixture": "morning", "principal": "driver:DRV006", "shipment": "SHP1006",
    "turns": [
        ("Tyre damaged near Shahpura, around 90 minutes late", [
            {"call": "get_trip_context"},
            {"call": "record_eta", "args": {"kind": "DELAY_MINUTES", "minutes": 90, "minutes_meaning": "UNKNOWN",
                                            "cause": "BREAKDOWN_NOT_FIXED", "hedged": True}},
            {"text": "Sorry about the tyre. Is it fixed now, and is 90 minutes the total delay to reaching Jaipur DC, not just the repair time?"},
        ]),
        ("fixed now, 90 min is total. anything after 7", [
            {"call": "record_eta", "args": {"kind": "DELAY_MINUTES", "minutes": 90, "minutes_meaning": "TOTAL_DELAY",
                                            "cause": "BREAKDOWN_FIXED", "hedged": True}},
            {"call": "set_constraints", "args": {"earliest_local": "7"}},
            {"call": "get_options", "args": {"limit": 3}},
            {"text": "Thanks. That puts you at about 11:30. Windows free when I checked at 09:36, from 19:00: "
                     "1) D1 19:00–19:45, 2) D2 19:00–19:45, 3) D3 19:00–19:45. Which one suits you?"},
        ]),
        ("the second one works, but I must leave by 9", [
            {"call": "set_constraints", "args": {"latest_local": "9", "latest_meaning": "GATE_OUT"}},
            {"call": "select_option", "args": {"option_number": 2}},
            {"text": "Done: confirmed on D2, 19:00–19:45 today, so you can leave well before 21:00. Your old 10:00 booking is released."},
        ]),
        ("actually I can come earlier, anything after 2 pm?", [
            {"call": "set_constraints", "args": {"earliest_local": "2pm"}},
            {"call": "get_options", "args": {"limit": 3}},
            {"text": "Checked at 09:36: 1) D1 14:00–14:45, 2) D2 14:00–14:45, 3) D3 14:00–14:45. Your 19:00 booking stays until you pick one."},
        ]),
        ("take the first one", [
            {"call": "select_option", "args": {"option_number": 1}},
            {"text": "Confirmed: D1, 14:00–14:45 today. Your 19:00 booking is released."},
        ]),
    ],
}

SHP1015 = {
    "fixture": "evening", "principal": "driver:DRV015", "shipment": "SHP1015",
    "turns": [
        ("Evening traffic. ETA 6:30. Can the reefer unload tonight?", [
            {"call": "get_trip_context"},
            {"call": "record_eta", "args": {"kind": "ARRIVAL_TIME", "arrival_local": "6:30", "cause": "TRAFFIC", "hedged": False}},
            {"call": "get_options", "args": {"limit": 3}},
            {"call": "hand_off", "args": {"trigger": "NO_FEASIBLE_SLOT", "summary": "reefer arriving 18:30; only reefer dock in maintenance until close"}},
            {"text": "I'm sorry: the only reefer dock (D5) is under planned maintenance 18:00–22:00, so there is no safe slot tonight. "
                     "I've passed this to the Jaipur operations coordinator, who will reply by 17:00. Your 17:00 booking stays on record until they decide."},
        ]),
        ("ok what happens now", [
            {"call": "get_status"},
            {"text": "Your case is with the Jaipur operations coordinator. You'll get their reply here; nothing changes until then."},
        ]),
    ],
}

THR010 = {
    "fixture": "morning", "principal": "driver:DRV004", "shipment": None,
    "turns": [
        ("I will be late by 45 minutes.", [
            {"call": "get_trip_context"},
            {"text": "You have two trips today: ORD-260804-004 (already in the Jaipur yard) and ORD-260804-020. Which one is 45 minutes late?"},
        ]),
        ("the 020 one", [
            {"call": "choose_trip", "args": {"shipment_id": "SHP1020"}},
            {"call": "record_eta", "args": {"kind": "DELAY_MINUTES", "minutes": 45, "minutes_meaning": "TOTAL_DELAY", "cause": "UNKNOWN", "hedged": False}},
            {"text": "Noted for ORD-260804-020: about 18:45 against your 18:00–19:00 booking. Do you want me to look for a later window?"},
        ]),
    ],
}

THR011 = {
    "fixture": "morning", "principal": "driver:DRV001", "shipment": "SHP1017",
    "turns": [
        ("What slots are possible after 1 PM if I reach around 12:45?", [
            {"call": "get_trip_context"},
            {"call": "set_constraints", "args": {"earliest_local": "1pm"}},
            {"call": "get_options", "args": {"limit": 3}},
            {"text": "Free when checked at 09:36 (not reserved): 1) D1 13:00–13:50, 2) D2 13:00–13:50, 3) D3 13:00–13:50. "
                     "Confirming one would need a verified vehicle weight. Your 12:00 booking is unchanged unless you choose."},
        ]),
    ],
}

SHP1013 = {   # MSG005 "I am late by one hour." — late against what, and is it final? (decision register, MSG005)
    "fixture": "morning", "principal": "driver:DRV013", "shipment": "SHP1013",
    "turns": [
        ("I am late by one hour.", [
            {"call": "get_trip_context"},
            {"call": "record_eta", "args": {"kind": "DELAY_MINUTES", "minutes": 60, "minutes_meaning": "UNKNOWN",
                                            "cause": "UNKNOWN", "hedged": False}},
            {"text": "Thanks for telling us. What time do you now expect to reach the gate, and could the delay still grow?"},
        ]),
        ("reaching the gate at 11, it won't get worse", [
            {"call": "record_eta", "args": {"kind": "ARRIVAL_TIME", "arrival_local": "11", "cause": "UNKNOWN", "hedged": False}},
            {"text": "Noted: about 11:00 at the gate. Your request is still waiting for confirmation; nothing has been booked or changed."},
        ]),
    ],
}

ON_TIME = {   # next best action: acknowledge, do not reschedule
    "fixture": "morning", "principal": "driver:DRV008", "shipment": "SHP1019",
    "turns": [("On schedule, will reach Jaipur DC by 3:30 pm", [
        {"call": "get_trip_context"},
        {"text": "Thanks for the update. Your 16:00–17:00 slot on D4 is unchanged; see you at the gate."}])],
}

FABRICATED_TIME = {
    "fixture": "morning", "principal": "driver:DRV006", "shipment": "SHP1006",
    "turns": [("any slot after 12?", [
        {"call": "set_constraints", "args": {"earliest_local": "12"}},
        {"call": "get_options", "args": {"limit": 3}},
        {"text": "Good news, D4 is free at 12:10 for you."},          # 12:10 never appeared in tool output
        {"text": "Sorry — D4 at 12:10 then."},                         # the rewrite invents it again -> fixed text
    ])],
}

FABRICATED_TIME_FIXED = {
    "fixture": "morning", "principal": "driver:DRV006", "shipment": "SHP1006",
    "turns": [("any slot after 12?", [
        {"call": "set_constraints", "args": {"earliest_local": "12"}},
        {"call": "get_options", "args": {"limit": 3}},
        {"text": "Good news, D4 is free at 12:10 for you."},
        {"text": "Free when checked: 1) D1 13:00–13:45, 2) D2 13:00–13:45, 3) D3 13:00–13:45. Which one?"},   # corrected
    ])],
}

ALL = {"SHP1006": SHP1006, "SHP1015": SHP1015, "THR010": THR010, "THR011": THR011}
# evaluation corpus: (script, expected outcome)
EVAL = {"SHP1006": (SHP1006, "CONFIRMED"), "SHP1015": (SHP1015, "ESCALATED"), "THR010": (THR010, "ETA_RECORDED"),
        "THR011": (THR011, "OPTIONS_ONLY"), "SHP1013": (SHP1013, "ETA_RECORDED"), "ON_TIME": (ON_TIME, "ACKNOWLEDGED")}
