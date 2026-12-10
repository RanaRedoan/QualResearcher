"""Every kind of recording the app knows, in one place: its name, the short badge shown in the
list, how Gemini should name the speakers, and which details box the upload form shows.

Speaker labels are stored in English ("Participant 3") and shown in Bangla in the app and in
Word ("অংশগ্রহণকারী ৩") by transcription.report.bangla_label."""

INTERVIEW, SESSION = "interview", "session"

TYPES = {
    "IDI": {"label": "In-depth interview (IDI)", "tile": "In-depth interview", "hint": "IDI", "badge": "IDI",
            "group": INTERVIEW, "lead": "Interviewer", "others": None, "one": "Respondent"},
    "KII": {"label": "Key informant interview (KII)", "tile": "Key informant", "hint": "KII", "badge": "KII",
            "group": INTERVIEW, "lead": "Interviewer", "others": None, "one": "Respondent"},
    "FGD": {"label": "Focus group discussion (FGD)", "tile": "Group discussion", "hint": "FGD", "badge": "FGD",
            "group": INTERVIEW, "lead": "Moderator", "others": "Participant"},
    "CASE": {"label": "Case study", "tile": "Case study", "hint": "One respondent", "badge": "CASE",
             "group": INTERVIEW, "lead": "Interviewer", "others": None, "one": "Respondent"},
    "MEETING": {"label": "Meeting", "tile": "Meeting", "hint": "Chair + participants", "badge": "MTG",
                "group": SESSION, "lead": "Chair", "others": "Participant"},
    "CLASS": {"label": "Class / lecture", "tile": "Class / lecture", "hint": "Teacher + students", "badge": "CLS",
              "group": SESSION, "lead": "Teacher", "others": "Student"},
    "WORKSHOP": {"label": "Workshop / training", "tile": "Workshop / training", "hint": "Trainer + participants",
                 "badge": "WKS", "group": SESSION, "lead": "Trainer", "others": "Participant"},
    "PANEL": {"label": "Panel / talk show", "tile": "Panel / talk show", "hint": "Host + guests", "badge": "PNL",
              "group": SESSION, "lead": "Host", "others": "Guest"},
    "SPEECH": {"label": "Speech", "tile": "Speech", "hint": "One speaker", "badge": "SPC",
               "group": SESSION, "lead": "Speaker", "others": "Audience"},
    "OTHER": {"label": "Other", "tile": "Other", "hint": "Speaker 1, 2 …", "badge": "OTH",
              "group": SESSION, "lead": None, "others": "Speaker"},
}

CHOICES = [(code, t["label"]) for code, t in TYPES.items()]

# How Gemini is told to label speakers, per type.
_SCHEMES = {
    "FGD": 'Use "Moderator" for the facilitator, "Note-taker" if they speak, and "Participant 1", '
           '"Participant 2", … for group members (number them in the order they first speak).',
    "MEETING": 'Use "Chair" for the person chairing or leading the meeting (only if someone clearly does), '
               'and "Participant 1", "Participant 2", … for everyone else (number them in the order they first '
               'speak, and keep the same number for the same voice all through).',
    "CLASS": 'Use "Teacher" for the teacher or lecturer, and "Student 1", "Student 2", … for students who '
             'speak (number them in the order they first speak; keep the same number for the same voice).',
    "WORKSHOP": 'Use "Trainer" for the trainer or facilitator (if there are two, "Trainer 1" and "Trainer 2"), '
                'and "Participant 1", "Participant 2", … for participants, numbered in the order they first speak.',
    "PANEL": 'Use "Host" for the host or moderator, "Guest 1", "Guest 2", … for the guests or panellists, and '
             '"Audience 1", "Audience 2", … for anyone from the audience.',
    "SPEECH": 'Use "Speaker" for the main speaker. If people from the audience speak, use "Audience 1", '
              '"Audience 2", ….',
    "OTHER": 'Use "Speaker 1", "Speaker 2", … numbered in the order people first speak; keep the same number '
             'for the same voice all through the recording.',
}
_DEFAULT_SCHEME = ('Use "Interviewer" for the person asking questions and "Respondent" for the person '
                   'answering. Anyone else who speaks: "Other 1", "Other 2", ….')


def get(code):
    return TYPES.get(code) or TYPES["OTHER"]


def speaker_scheme(code):
    return _SCHEMES.get(code, _DEFAULT_SCHEME)


def badge(code):
    return get(code)["badge"]


def is_interview(code):
    return get(code)["group"] == INTERVIEW


def default_speakers(code):
    """Labels offered when typing a missing part by hand, before anyone has spoken."""
    t = get(code)
    if t["others"] is None:
        return [t["one"], t["lead"]]
    return [x for x in (t["lead"], f"{t['others']} 1", f"{t['others']} 2") if x]


def preview_roles(code):
    """(lead, numbered role) for the upload form's 'Speakers will be named' line."""
    t = get(code)
    return t["lead"], (t["others"] or t["one"])
