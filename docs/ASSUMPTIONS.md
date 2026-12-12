# Assumptions and implementation notes

- The technical specification is treated as the binding source of requirements. Its source project description was not present in this folder.
- Candidate profiles remain operator-edited Python dictionaries. The included `jane_doe` entry is deliberately a placeholder: Live mode is blocked until consent, a real profile, and a real resume are configured.
- The operator's daily cap includes initial sends and follow-ups recorded in the CSV history. Test mode has a hard maximum of three EML exports per run.
- LinkedIn selectors and content layouts can change. The scraper is read-only, human-paced, and stops on detected login or challenge pages.
- If Gmail connection drops after a send call, delivery cannot be determined safely. The implementation records a failed outcome rather than retrying that same record automatically.
- Unsupported resume layouts fail with a request to add a client-specific customizer; source resumes are copied before editing.
- A bundled Python runtime was available for syntax and local checks, but the computer does not currently have all dependencies from `requirements.txt` installed. Install the project requirements before running the CLI or pytest suite.
