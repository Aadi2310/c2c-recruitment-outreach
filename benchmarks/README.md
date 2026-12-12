# LinkedIn post filter benchmark

`real_world_linkedin_posts.csv` contains 20 short, PII-redacted excerpts from publicly indexed LinkedIn job posts and recruiter posts. Each row links to its public source and is manually labeled for one fixed scenario: whether the post is an open, US-based C2C opportunity compatible with the sample `jane_doe` React Developer profile. Explicit W2-only openings, non-US jobs, mismatched roles, and consultant hotlists are labeled ineligible.

Run the reproducible evaluator from the project root:

```powershell
python benchmarks/evaluate_linkedin_accuracy.py
```

This is a convenience sample collected from targeted search results on 2026-12-11. It is small, non-random, and intentionally covers known boundary cases. The results measure only the text filter against these labels; they are not a statistically reliable estimate of production performance, LinkedIn scraping success, recruiter email extraction, or candidate-specific qualification. Review labels before use and grow the set from a chronological sample of actual operator-reviewed posts.
