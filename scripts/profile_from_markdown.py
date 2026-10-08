"""Turn your existing profile.md into config/profile.json (stored in the `about` field).

    python scripts/profile_from_markdown.py profile.md > config/profile.json
Then fill in the structured fields (visa, minimum_salary, excluded companies...) for the hard rules.
"""
import json
import sys

if len(sys.argv) != 2:
    sys.exit("usage: profile_from_markdown.py profile.md")
about = open(sys.argv[1], encoding="utf-8").read()
print(json.dumps({"about": about, "skills": [], "technologies": [], "experience_years": {}, "education": [],
                  "current_location": "", "target_locations": [], "preferred_work_mode": [],
                  "work_authorization": [], "visa_requirements": [], "preferred_roles": [], "excluded_roles": [],
                  "preferred_companies": [], "excluded_companies": [], "industries": [], "minimum_salary": None},
                 indent=2))
