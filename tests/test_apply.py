"""Apply helper decisions: what gets typed where, and what is left to the human."""

from types import SimpleNamespace

from jobagent.apply import (apply_target, build_answers, choice_for, combobox_text, looks_submitted,
                            text_key)

P = {"name": "Asha Rao", "email": "k@example.com", "years_experience": 2,
     "preferences": {"preferred_cities": ["Bengaluru", "Bangalore", "Pune", "Remote"]},
     "apply": {"phone": "+91 90000 00000", "github": "https://github.com/x", "linkedin": "",
               "current_company": "Softmusk", "notice_period": "15 days", "willing_to_relocate": "Yes"}}
A = build_answers(P)


def test_answers():
    assert A["first_name"] == "Asha" and A["last_name"] == "Rao" and A["years"] == "2"
    assert A["linkedin"] == "" and "Pune" in A["cities"]


def test_text_fields():
    assert text_key("First Name*") == "first_name"
    assert text_key("Full name ✱") == "full_name"
    assert text_key("Email ✱") == "email"
    assert text_key("Phone number") == "phone"
    assert text_key("LinkedIn Profile") == "linkedin"
    assert text_key("What is the name of your current employer?*") == "current_company"
    assert text_key("Total years of experience? ✱") == "years"
    assert text_key("Notice Period ✱") == "notice_period"
    assert text_key("", "urls[GitHub]") == "github"
    # free text, salary and agreements stay with the human
    assert text_key("Why do you want to join us? " + "x" * 120) is None
    assert text_key("Current CTC") == "current_ctc" and A["current_ctc"] == ""
    assert text_key("Please review the NDA and indicate your agreement by typing your full name") is None


def test_choices():
    yn = ["Yes", "No"]
    assert choice_for("Will you now or in the future require sponsorship for a visa?", yn, A, True) == "No"
    assert choice_for("Are you legally authorized to work in India?", yn, A, True) == "Yes"
    assert choice_for("Are you authorized to work in the United States?", yn, A, True) is None
    assert choice_for("Sponsorship needed?", yn, A, in_india=False) is None
    assert choice_for("Have you previously worked at GitLab?", yn, A, True) == "No"
    assert choice_for("Gender", ["Male", "Female", "Decline to self identify"], A, True) == "Decline to self identify"
    assert choice_for("Notice period", ["Immediate", "15 days", "30 days", "60 days"], A, True) == "15 days"
    assert choice_for("Which location are you applying for?", ["Mumbai", "Bangalore, Karnataka"], A, True) == "Bangalore, Karnataka"
    assert choice_for("What is your location?", ["Afghanistan", "India", "Indonesia"], A, True) == "India"
    assert choice_for("Years of experience", ["0-1", "2-3", "4-6", "7+"], A, True) == "2-3"
    assert choice_for("I acknowledge the privacy notice", yn, A, True) is None


def test_combobox():
    assert combobox_text("Country*", A, True) == "India"
    assert combobox_text("Location (City)*", A, True) == ""  or combobox_text("Location (City)*", A, True) is None
    assert combobox_text("Will you now or in the future require sponsorship for a visa to work in this location?", A, True) == "No"
    assert combobox_text("Do you have hands-on experience with Identity & Access Management?", A, True) is None


def test_targets():
    slugs = {"rubrik": "rubrik"}
    gh = SimpleNamespace(source="greenhouse", company="Rubrik", external_id="8349847", apply_url="",
                         url="https://www.rubrik.com/careers/job.8349847?gh_jid=8349847")
    assert apply_target(gh, slugs) == "https://job-boards.greenhouse.io/embed/job_app?for=rubrik&token=8349847"
    lv = SimpleNamespace(source="lever", company="X", external_id="1", apply_url="", url="https://jobs.lever.co/x/1")
    assert apply_target(lv, slugs).endswith("/1/apply")
    ab = SimpleNamespace(source="ashby", company="X", external_id="1", apply_url="", url="https://jobs.ashbyhq.com/x/1")
    assert apply_target(ab, slugs).endswith("/1/application")


def test_submitted():
    assert looks_submitted("https://x", "Thank you for applying to Acme!")
    assert looks_submitted("https://x", "Your application has been submitted.")
    assert looks_submitted("https://jobs.lever.co/x/1/thanks", "")
    assert not looks_submitted("https://x/apply", "Submit application")


def test_legal_name_and_start_date():
    assert text_key("Legal Name*") == "full_name"
    assert text_key("When can you start a new role?") == "notice_period"


def test_current_firm():
    assert text_key("Please share the name of your current firm. *") == "current_company"
    assert text_key("Please list your most recent Employer here.") == "current_company"
