"""Canonical job-description terms and role-domain classification."""
from __future__ import annotations
import re

JD_KEYWORDS = ["Java", "Spring Boot", "Spring", "Hibernate", "JPA", "Microservices", "REST", "GraphQL",
"Kafka", "RabbitMQ", "Python", "Django", "Flask", "FastAPI", "JavaScript", "TypeScript", "React", "Redux",
"Next.js", "Angular", "Vue", "Node.js", "Express.js", "NestJS", ".NET", "C#", "ASP.NET", "C++", "Golang",
"Rust", "Scala", "Kotlin", "PHP", "Laravel", "Ruby", "Rails", "SQL", "PostgreSQL", "MySQL", "Oracle",
"SQL Server", "MongoDB", "Redis", "Cassandra", "DynamoDB", "Elasticsearch", "AWS", "Azure", "GCP", "Docker",
"Kubernetes", "Terraform", "Jenkins", "CI/CD", "Git", "GitHub Actions", "Ansible", "Linux", "Snowflake",
"Databricks", "Apache Spark", "Hadoop", "Airflow", "dbt", "Tableau", "Power BI", "Pandas", "TensorFlow",
"PyTorch", "Machine Learning", "Agile", "Scrum", "JUnit", "Selenium", "Cypress", "Jest", "HTML", "CSS",
"Tailwind", "Salesforce", "ServiceNow", "SAP", "OAuth", "JWT", "Prometheus", "Grafana"]
CASE_SENSITIVE_KEYWORDS = {"REST", "SAP"}
DOMAIN_TAGS: dict[str, list[str]] = {
"java": ["java", "spring", "spring boot", "j2ee", "jee", "hibernate", "jvm"],
"python": ["python", "django", "flask", "fastapi"],
"dotnet": [".net", "dotnet", "c#", "asp.net", "vb.net"],
"javascript_frontend": ["react", "angular", "vue", "frontend", "front-end", "front end", "ui developer", "ui engineer", "javascript", "typescript"],
"nodejs": ["node", "node.js", "nodejs", "express.js"], "fullstack": ["full stack", "full-stack", "fullstack"],
"devops": ["devops", "sre", "site reliability", "platform engineer", "cloud engineer", "infrastructure engineer", "release engineer", "build engineer"],
"qa": ["qa", "sdet", "quality assurance", "test engineer", "tester", "test automation", "automation tester"],
"salesforce": ["salesforce", "sfdc", "apex", "lightning"], "servicenow": ["servicenow"], "sap": ["sap", "abap"],
"data_engineer": ["data engineer", "etl", "big data", "data pipeline", "databricks", "hadoop", "spark"],
"data_science": ["data scientist", "machine learning", "ml engineer", "ai engineer", "nlp", "computer vision", "data science"],
"data_analyst": ["data analyst", "bi developer", "power bi", "tableau", "business intelligence"],
"business_analyst": ["business analyst", "product owner"], "project_mgmt": ["project manager", "program manager", "scrum master"],
"security": ["security engineer", "cybersecurity", "soc analyst", "penetration", "infosec"],
"network": ["network engineer", "network administrator"], "dba": ["dba", "database administrator"],
"mainframe": ["mainframe", "cobol", "as400"], "mobile_android": ["android", "kotlin"],
"mobile_ios": ["ios", "swift developer", "objective-c"], "golang": ["golang"], "php": ["php", "laravel"],
"ruby": ["ruby", "rails"], "cpp": ["c++", "embedded"], "cloud": ["aws", "azure", "gcp", "cloud architect", "solutions architect"]}


def keyword_pattern(term: str) -> re.Pattern[str]:
    """Build a boundary-aware keyword regex, respecting designated case-sensitive terms."""
    return re.compile(r"(?<![A-Za-z0-9+#.])" + re.escape(term) + r"(?![A-Za-z0-9+#])",
                      0 if term in CASE_SENSITIVE_KEYWORDS else re.IGNORECASE)


def find_keywords(text: str, keywords: list[str] = JD_KEYWORDS, limit: int | None = None) -> list[str]:
    """Return canonical matched terms ordered by first occurrence in the source text."""
    found: list[tuple[int, int, str]] = []
    for order, term in enumerate(keywords):
        match = keyword_pattern(term).search(text)
        if match:
            found.append((match.start(), order, term))
    found.sort()
    result = [item[2] for item in found]
    return result[:limit] if limit is not None else result


def domain_tags(text: str) -> set[str]:
    """Return domain tags whose trigger phrases appear as bounded terms."""
    tags = set()
    for tag, phrases in DOMAIN_TAGS.items():
        if any(re.search(r"(?<![A-Za-z0-9+#])" + re.escape(phrase) + r"(?![A-Za-z0-9+#])", text, re.I)
               for phrase in phrases):
            tags.add(tag)
    return tags
