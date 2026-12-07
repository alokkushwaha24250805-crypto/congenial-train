import os
import re
import json
import requests
import streamlit as st
import streamlit.components.v1 as components
from pydantic import BaseModel, Field
from google import genai
from google.genai import types

# ---------------------------------------------------------
# 1. PAGE CONFIG & GEMINI CLIENT SETUP
# ---------------------------------------------------------
st.set_page_config(
    page_title="GitHub Project Explainer",
    page_icon="🔍",
    layout="wide",
)

api_key = "AQ.Ab8RN6Jv6cWuSS8CPowR9qz76aT0LvsMJHCm_YSmHnJJ9ao_Ig"
if not api_key:
    st.error("⚠️ `GEMINI_API_KEY` environment variable is missing. Set it before running.")
    st.stop()

client = genai.Client(api_key=api_key)

# ---------------------------------------------------------
# 2. STRUCTURED OUTPUT SCHEMA (PYDANTIC)
# ---------------------------------------------------------
class TechItem(BaseModel):
    name: str = Field(description="Name of the framework, language, or library")
    role: str = Field(description="What this technology is used for in the project")

class FolderGuideItem(BaseModel):
    path: str = Field(description="Folder or key file path (e.g., src/api/)")
    purpose: str = Field(description="Clear explanation of its responsibility")

class RepoExplanation(BaseModel):
    project_name: str = Field(description="Clean display name of the repository")
    one_line_pitch: str = Field(description="A crisp 1-sentence summary of what the project does")
    architecture_overview: str = Field(
        description="2-3 paragraphs explaining how the system works end-to-end"
    )
    tech_stack: list[TechItem] = Field(description="Core technologies detected in the repo")
    mermaid_diagram: str = Field(
        description=(
            "Valid Mermaid.js flowchart code starting with 'graph TD'. "
            "Use simple alphanumeric node IDs and quoted labels like A[\"Client\"] --> B[\"API\"]. "
            "Do NOT include markdown code fences (```)."
        )
    )
    folder_structure_guide: list[FolderGuideItem] = Field(
        description="Breakdown of the most important folders and files"
    )
    entry_point_walkthrough: str = Field(
        description="Step-by-step trace of what happens when the application starts or runs"
    )
    quick_start_commands: list[str] = Field(
        description="Exact terminal commands to install and run the project locally"
    )


# ---------------------------------------------------------
# 3. GITHUB REPO FETCHER
# ---------------------------------------------------------
IGNORE_DIRS = (
    "node_modules/", ".git/", "dist/", "build/", "__pycache__/",
    ".next/", "venv/", ".venv/", "vendor/", "coverage/", ".github/"
)
IGNORE_EXTS = (
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".woff", ".woff2",
    ".ttf", ".eot", ".mp4", ".pdf", ".zip", ".lock", ".min.js", ".map"
)
PRIORITY_FILES = {
    "readme.md", "package.json", "requirements.txt", "pyproject.toml",
    "cargo.toml", "go.mod", "docker-compose.yml", "dockerfile",
    "main.py", "app.py", "server.js", "index.js", "index.ts",
    "src/main.py", "src/app.py", "src/index.js", "src/index.ts",
    "src/app.tsx", "src/app/page.tsx", "manage.py"
}

def parse_github_url(url: str):
    match = re.search(r"github\.com/([^/]+)/([^/#?]+)", url.strip())
    if not match:
        return None, None
    owner, repo = match.group(1), match.group(2)
    if repo.endswith(".git"):
        repo = repo[:-4]
    return owner, repo

@st.cache_data(ttl=1800, show_spinner=False)
def fetch_repo_context(owner: str, repo: str) -> dict:
    headers = {"Accept": "application/vnd.github.v3+json"}
    gh_token = os.environ.get("GITHUB_TOKEN")
    if gh_token:
        headers["Authorization"] = f"Bearer {gh_token}"

    # 1. Get repo metadata (including default branch)
    repo_resp = requests.get(f"https://api.github.com/repos/{owner}/{repo}", headers=headers, timeout=10)
    if repo_resp.status_code != 200:
        raise ValueError(f"GitHub API Error ({repo_resp.status_code}): Check if the repo is public and exists.")
    repo_data = repo_resp.json()
    default_branch = repo_data.get("default_branch", "main")

    # 2. Fetch recursive file tree
    tree_url = f"https://api.github.com/repos/{owner}/{repo}/git/trees/{default_branch}?recursive=1"
    tree_resp = requests.get(tree_url, headers=headers, timeout=10)
    if tree_resp.status_code != 200:
        raise ValueError("Could not fetch repository file tree.")

    raw_tree = tree_resp.json().get("tree", [])
    clean_paths = []
    files_to_fetch = []

    for item in raw_tree:
        path = item["path"]
        lower_path = path.lower()
        if any(lower_path.startswith(d) or f"/{d}" in lower_path for d in IGNORE_DIRS):
            continue
        if lower_path.endswith(IGNORE_EXTS):
            continue
        clean_paths.append(path)

        if item["type"] == "blob" and (
            lower_path in PRIORITY_FILES or lower_path.split("/")[-1] in PRIORITY_FILES
        ):
            files_to_fetch.append(path)

    # Cap file tree to top 180 paths and key files to top 8
    clean_paths = clean_paths[:180]
    files_to_fetch = files_to_fetch[:8]

    # 3. Fetch raw contents of key anchor files
    file_contents = {}
    for path in files_to_fetch:
        raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{default_branch}/{path}"
        r = requests.get(raw_url, headers=headers, timeout=10)
        if r.status_code == 200:
            # Truncate very large files to keep context focused
            file_contents[path] = r.text[:8000]

    return {
        "full_name": repo_data.get("full_name"),
        "description": repo_data.get("description", ""),
        "stars": repo_data.get("stargazers_count", 0),
        "language": repo_data.get("language", "Unknown"),
        "tree": clean_paths,
        "key_files": file_contents,
    }


# ---------------------------------------------------------
# 4. GEMINI ANALYSIS & MERMAID RENDERER
# ---------------------------------------------------------
@st.cache_data(ttl=1800, show_spinner=False)
def analyze_repo_with_gemini(repo_context: dict) -> dict:
    prompt = f"""
Analyze this GitHub repository and produce a clear, developer-friendly architectural guide.

Repository: {repo_context['full_name']}
Description: {repo_context['description']}
Primary Language: {repo_context['language']}

--- FILE STRUCTURE (Filtered) ---
{chr(10).join(repo_context['tree'])}

--- KEY FILE CONTENTS ---
{json.dumps(repo_context['key_files'], indent=2)}
"""

    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=(
                "You are a senior software architect helping developers onboard onto unfamiliar "
                "open-source codebases. Be concrete, accurate to the actual files provided, and "
                "ensure the Mermaid diagram syntax is valid and clean."
            ),
            response_mime_type="application/json",
            response_schema=RepoExplanation,
            temperature=0.2,
        ),
    )
    return json.loads(response.text)

def render_mermaid(mermaid_code: str, height: int = 420):
    # Strip accidental markdown fences if present
    clean_code = re.sub(r"^```(?:mermaid)?\s*|\s*```$", "", mermaid_code.strip(), flags=re.MULTILINE)
    html = f"""
    <div style="background: #ffffff; padding: 16px; border-radius: 10px; border: 1px solid #e5e7eb;">
      <pre class="mermaid">
{clean_code}
      </pre>
    </div>
    <script type="module">
      import mermaid from '[https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs](https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs)';
      mermaid.initialize({{ startOnLoad: true, theme: 'default' }});
    </script>
    """
    components.html(html, height=height, scrolling=True)


# ---------------------------------------------------------
# 5. STREAMLIT UI
# ---------------------------------------------------------
st.title("🔍 GitHub Project Explainer")
st.caption("Paste any public GitHub repository URL to get an instant architectural breakdown powered by Gemini 2.5 Flash.")

# Preset demo buttons so your live pitch never stalls
st.markdown("**Quick Demo Repos:**")
col1, col2, col3 = st.columns(3)
if col1.button("⚡ FastAPI (Python)", use_container_width=True):
    st.session_state["repo_url"] = "[https://github.com/fastapi/fastapi](https://github.com/fastapi/fastapi)"
if col2.button("🎨 Excalidraw (TypeScript)", use_container_width=True):
    st.session_state["repo_url"] = "[https://github.com/excalidraw/excalidraw](https://github.com/excalidraw/excalidraw)"
if col3.button("🤖 Browser-Use (AI Agent)", use_container_width=True):
    st.session_state["repo_url"] = "[https://github.com/browser-use/browser-use](https://github.com/browser-use/browser-use)"

repo_url = st.text_input(
    "GitHub Repository URL",
    value=st.session_state.get("repo_url", ""),
    placeholder="[https://github.com/owner/repository](https://github.com/owner/repository)",
)

if st.button("Analyze Repository", type="primary"):
    owner, repo = parse_github_url(repo_url)
    if not owner or not repo:
        st.warning("Please enter a valid GitHub repository URL (e.g., `[https://github.com/fastapi/fastapi](https://github.com/fastapi/fastapi)`).")
    else:
        try:
            with st.spinner(f"Fetching file tree & key files for `{owner}/{repo}`..."):
                context = fetch_repo_context(owner, repo)
                st.session_state["current_context"] = context

            with st.spinner("Gemini is analyzing the architecture..."):
                analysis = analyze_repo_with_gemini(context)
                st.session_state["current_analysis"] = analysis
                st.session_state["chat_history"] = []
        except Exception as e:
            st.error(f"Error: {e}")

# Render Results if available
if "current_analysis" in st.session_state and "current_context" in st.session_state:
    data = st.session_state["current_analysis"]
    ctx = st.session_state["current_context"]

    st.divider()
    header_col1, header_col2 = st.columns([4, 1])
    header_col1.subheader(f"📦 {data['project_name']}")
    header_col1.markdown(f"**{data['one_line_pitch']}**")
    header_col2.metric("GitHub Stars", f"{ctx['stars']:,}")

    tab_overview, tab_diagram, tab_folders, tab_chat = st.tabs([
        "📖 Architecture & Stack",
        "🗺️ Visual Diagram",
        "📂 Folder & Entry Point",
        "💬 Ask the Repo"
    ])

    with tab_overview:
        st.markdown("### How It Works")
        st.write(data["architecture_overview"])

        st.markdown("### Tech Stack")
        stack_cols = st.columns(2)
        for idx, tech in enumerate(data["tech_stack"]):
            with stack_cols[idx % 2]:
                st.info(f"**{tech['name']}** — {tech['role']}")

        st.markdown("### Quick Start")
        st.code("\n".join(data["quick_start_commands"]), language="bash")

    with tab_diagram:
        st.markdown("### System Architecture Flowchart")
        render_mermaid(data["mermaid_diagram"])
        with st.expander("View Raw Mermaid Code"):
            st.code(data["mermaid_diagram"], language="mermaid")

    with tab_folders:
        st.markdown("### Execution Entry Point Walkthrough")
        st.write(data["entry_point_walkthrough"])

        st.markdown("### Key Folders & Files")
        for item in data["folder_structure_guide"]:
            st.markdown(f"- **`{item['path']}`**: {item['purpose']}")

    with tab_chat:
        st.markdown("### Ask Follow-Up Questions About This Codebase")
        for msg in st.session_state.get("chat_history", []):
            with st.chat_message(msg["role"]):
                st.markdown(msg["content"])

        user_q = st.chat_input("e.g., Where is authentication handled? How do I add a new endpoint?")
        if user_q:
            st.session_state["chat_history"].append({"role": "user", "content": user_q})
            with st.chat_message("user"):
                st.markdown(user_q)

            with st.chat_message("assistant"):
                with st.spinner("Searching repository context..."):
                    followup_prompt = f"""
Based on this repository ({ctx['full_name']}) file tree and key files, answer the developer's question concisely and reference exact file paths where relevant.

File Tree:
{chr(10).join(ctx['tree'][:120])}

Key Files:
{json.dumps(ctx['key_files'])}

Question: {user_q}
"""
                    ans = client.models.generate_content(
                        model="gemini-3.5-flash-lite",
                        contents=followup_prompt,
                    )
                    st.markdown(ans.text)
                    st.session_state["chat_history"].append({"role": "assistant", "content": ans.text})