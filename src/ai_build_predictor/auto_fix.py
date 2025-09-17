import logging
import os
import re
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from git import Repo, GitCommandError

log = logging.getLogger(__name__)

# --- START: CORRECTED CLONE FUNCTION ---
def clone_or_use_local(repo_url: str, username: str, token: str, branch: str) -> Path:
    """Clones a specific branch of a Git repository into a temporary directory."""
    if not repo_url:
        raise ValueError("Repository URL must be provided.")
        
    temp_dir_path = Path(TemporaryDirectory(prefix="ai-fix-").name)
    log.info("Cloning branch '%s' from %s into %s", branch, repo_url, temp_dir_path)
    
    cleaned_url = repo_url.rstrip('/')
    repo_url_for_clone = cleaned_url
    if username and token and cleaned_url.startswith("https"):
        repo_url_for_clone = cleaned_url.replace("https://", f"https://{username}:{token}@")

    try:
        Repo.clone_from(
            repo_url_for_clone, 
            temp_dir_path,
            branch=branch,
            config='http.sslVerify=false',
            allow_unsafe_options=True 
        )
        log.info("Successfully cloned repository.")
    except GitCommandError as e:
        log.error(f"Failed to clone repository. Error: {e.stderr or e}", exc_info=True)
        raise
        
    return temp_dir_path

def parse_file_blocks(text: str) -> dict[str, str]:
    blocks = {}
    for match in re.finditer(r"```(?:\w*\n)?(.+?)\n([\s\S]*?)```", text):
        path, body = match.group(1).strip(), match.group(2)
        blocks[path] = body.rstrip("\n")
    return blocks or { "unknown_file": text }

class AutoFixer:
    def __init__(self, repo_path: Path, branch: str, gitlab_username: str, gitlab_token: str, llm):
        if not all([repo_path, branch, gitlab_username, gitlab_token, llm]):
            raise ValueError("All arguments for AutoFixer must be provided.")
        
        self.repo_path = repo_path
        self.repo = Repo(repo_path)
        self.branch = branch
        self.llm = llm
        self.username = gitlab_username
        self.token = gitlab_token
        
        self.repo.config_writer().set_value("user", "name", "AI Fixer Bot").release()
        self.repo.config_writer().set_value("user", "email", "ai-fixer@example.com").release()

    def apply_fixes(self, fixes_json_string: str, repo_url: str) -> str:
        """Reads a JSON list of fixes, applies each one, commits, and pushes."""
        try:
            fixes = json.loads(fixes_json_string)
            if not isinstance(fixes, list) or not fixes:
                return "No valid fixes provided to apply."

            log.info(f"Checking out and pulling latest changes for branch '{self.branch}'...")
            self.repo.git.checkout(self.branch)
            self.repo.remotes.origin.pull()

            for fix in fixes:
                file_path_str = fix.get("file")
                instruction = fix.get("fix")
                if not file_path_str or not instruction:
                    continue

                log.info(f"Applying fix to '{file_path_str}': {instruction}")
                
                abs_path = self.repo_path / file_path_str
                if not abs_path.exists():
                    log.warning(f"File '{file_path_str}' not found in repo, skipping fix.")
                    continue
                
                original_content = abs_path.read_text(encoding="utf-8")
                
                prompt = (
                    "You are an expert developer who precisely modifies code based on instructions.\n"
                    "You will be given an instruction and the full original content of a file.\n"
                    "Your task is to apply the instruction and return only the new, complete, and corrected file content.\n"
                    "Do not add any explanation, conversation, or markdown code blocks. Output only the raw file content.\n\n"
                    f"INSTRUCTION: {instruction}\n\n"
                    "--- ORIGINAL FILE CONTENT ---\n"
                    f"{original_content}"
                )
                
                # Handling both LangChain and other LLM client responses
                new_content_response = self.llm.invoke(prompt)
                new_content = getattr(new_content_response, 'content', str(new_content_response))

                abs_path.write_text(new_content, encoding="utf-8")
                self.repo.git.add(str(abs_path))
                log.info(f"Applied and staged fix for {file_path_str}")

            if not self.repo.is_dirty(index=True):
                return "Applying fixes resulted in no changes. Nothing to commit."

            commit_message = f"fix(ai): Automated remediation for branch '{self.branch}'"
            self.repo.index.commit(commit_message)
            log.info("Committed all AI-suggested changes.")

            base_url = repo_url.rstrip('/')
            auth_url = base_url.replace("https://", f"https://{self.username}:{self.token}@")
            self.repo.git.push(auth_url, self.branch)
            log.info("Push successful.")

            return f"Auto-fix successfully applied {len(fixes)} fix(es) and pushed to branch '{self.branch}'."

        except json.JSONDecodeError:
            return "Error: Could not parse the list of fixes."
        except GitCommandError as e:
            log.error(f"Git command failed during auto-fix: {e}", exc_info=True)
            self.repo.git.reset("--hard", "HEAD")
            return f"Git error during auto-fix: {e.stderr}"
        except Exception as e:
            log.error(f"An unexpected error occurred during auto-fix: {e}", exc_info=True)
            return "An unexpected error occurred during the auto-fix process."