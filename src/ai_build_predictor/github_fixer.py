import logging
import json
import base64
import re
from github import Github, GithubException, InputGitTreeElement

log = logging.getLogger(__name__)

class GitHubAutoFixer:
    def __init__(self, token: str, repo_owner: str, repo_name: str, branch: str, llm):
        if not all([token, repo_owner, repo_name, branch, llm]):
            raise ValueError("All arguments for GitHubAutoFixer must be provided.")
        
        self.github = Github(token)
        self.repo = self.github.get_repo(f"{repo_owner}/{repo_name}")
        self.branch = branch
        self.llm = llm

    def apply_fixes(self, fixes_json_string: str) -> str:
        try:
            fixes = json.loads(fixes_json_string)
            if not isinstance(fixes, list) or not fixes:
                return "No valid fixes provided to apply."

            branch_ref = self.repo.get_branch(self.branch)
            latest_commit_sha = branch_ref.commit.sha
            base_tree = self.repo.get_git_tree(latest_commit_sha)
            
            files_to_commit = {}

            for fix in fixes:
                file_path = fix.get("file")
                instruction = fix.get("fix")
                if not file_path or not instruction:
                    continue

                log.info(f"GITHUB FIXER: Applying fix to '{file_path}': {instruction}")
                
                try:
                    if file_path in files_to_commit:
                        current_content = files_to_commit[file_path]
                    else:
                        content_obj = self.repo.get_contents(file_path, ref=self.branch)
                        current_content = base64.b64decode(content_obj.content).decode('utf-8')

                    prompt = (
                        "You are an expert developer who precisely modifies code based on instructions.\n"
                        "You will be given an instruction and the full original content of a file.\n"
                        "Your task is to apply the instruction and return only the new, complete, and corrected file content.\n"
                        "Do not add any explanation, conversation, or markdown code blocks. Output only the raw file content.\n\n"
                        "You are a surgical code editing tool. Your task is to apply a single or multiple, fixes to the provided file content and output the complete, corrected file.\n"
                        "**CRITICAL RULE:** You must only change the code related to the instruction. All other lines, spacing, and formatting must remain exactly as they were in the original file.\n\n"
                        f"**Instruction:**\n{instruction}\n\n"
                        "--- ORIGINAL FILE CONTENT ---\n"
                        f"{current_content}\n\n"
                        "--- CORRECTED FULL FILE CONTENT ---"
                    )
                    
                    new_content_response = self.llm.invoke(prompt)
                    new_content = getattr(new_content_response, 'content', str(new_content_response))
                    
                    # Clean potential markdown backticks
                    new_content = re.sub(r'^```(?:\w*\n)?|```$', '', new_content, flags=re.MULTILINE).strip()

                    # Update our dictionary with the newly fixed content for the next loop iteration.
                    if new_content and new_content != current_content:
                        files_to_commit[file_path] = new_content
                    else:
                        log.warning(f"LLM returned unchanged content for '{file_path}'.")

                except Exception as e:
                    log.warning(f"Could not process or update file '{file_path}': {e}")

            new_tree_elements = []
            files_fixed_count = 0
            for file_path, final_content in files_to_commit.items():
                blob = self.repo.create_git_blob(final_content, "utf-8")
                element = InputGitTreeElement(path=file_path, mode='100644', type='blob', sha=blob.sha)
                new_tree_elements.append(element)
                files_fixed_count += 1
            
            if not new_tree_elements:
                return "AI fix resulted in no changes. Nothing to commit."

            new_tree = self.repo.create_git_tree(new_tree_elements, base_tree)
            commit_message = f"fix(ai): Automated remediation for branch '{self.branch}'"
            parent_commit = self.repo.get_git_commit(latest_commit_sha)
            new_commit = self.repo.create_git_commit(message=commit_message, tree=new_tree, parents=[parent_commit])
            
            git_ref = self.repo.get_git_ref(f"heads/{self.branch}")
            git_ref.edit(new_commit.sha)
            
            return f"Auto-fix successfully committed {files_fixed_count} file(s) to GitHub branch '{self.branch}'."

        except Exception as e:
            log.error(f"GitHub auto-fix error: {e}", exc_info=True)
            return f"GitHub auto-fix failed: {e}"
