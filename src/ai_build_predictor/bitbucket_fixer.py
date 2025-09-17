import logging
import json
import requests
import re
import difflib
from requests_toolbelt.multipart.encoder import MultipartEncoder

log = logging.getLogger(__name__)

class BitbucketAutoFixer:
    def __init__(self, workspace: str, repo_slug: str, access_token: str, bot_email: str, branch: str, llm):
        if not all([workspace, repo_slug, access_token, branch, llm]):
            raise ValueError("All arguments for BitbucketAutoFixer must be provided.")
        
        self.base_url = "https://api.bitbucket.org/2.0"
        self.workspace = workspace
        self.repo_slug = repo_slug
        self.access_token = access_token
        self.bot_email = bot_email or "ai-fixer@example.com"
        self.branch = branch
        self.llm = llm
        self.headers = {"Authorization": f"Bearer {self.access_token}"}

    def apply_fixes(self, fixes_json_string: str) -> str:
        try:
            fixes = json.loads(fixes_json_string)
            if not isinstance(fixes, list) or not fixes:
                return "No valid fixes provided to apply."

            commit_files = {}

            for fix in fixes:
                file_path = fix.get("file")
                instruction = fix.get("fix")
                if not file_path or not instruction:
                    continue

                log.info(f"BITBUCKET FIXER: Applying fix to '{file_path}': {instruction}")
                
                try:
                    # --- Fetch original file content ---
                    file_url = f"{self.base_url}/repositories/{self.workspace}/{self.repo_slug}/src/{self.branch}/{file_path}"
                    response = requests.get(file_url, headers=self.headers)
                    response.raise_for_status()
                    original_content = response.text

                    # --- Ask LLM for full corrected file (not a diff) ---
                    prompt = (
                        "You are an expert programmer.\n"
                        "You are an expert developer who precisely modifies code based on instructions.\n"
                        "You will be given an instruction and the full original content of a file.\n"
                        "Your task is to apply the instruction and return only the new, complete, and corrected file content.\n"
                        "Given the original file and an instruction, return the FULL corrected file content only.\n"
                        "Do not include explanations, markdown, or diff format — just the updated file content.\n\n"
                        f"INSTRUCTION: {instruction}\n\n"
                        "--- ORIGINAL FILE CONTENT ---\n"
                        f"{original_content}\n\n"
                        "--- UPDATED FILE CONTENT ---"
                    )
                    
                    llm_response = self.llm.invoke(prompt)
                    new_content = getattr(llm_response, 'content', str(llm_response)).strip()

                    if not new_content:
                        log.warning(f"LLM failed to generate new content for {file_path}.")
                        continue

                    # --- Generate diff locally to verify changes ---
                    diff = list(difflib.unified_diff(
                        original_content.splitlines(),
                        new_content.splitlines(),
                        fromfile=file_path,
                        tofile=file_path,
                        lineterm=""
                    ))

                    if not diff:
                        log.warning(f"BITBUCKET FIXER: LLM returned unchanged content for '{file_path}'.")
                        continue

                    # If diff exists, keep the new content for commit
                    commit_files[file_path] = new_content

                except Exception as e:
                    log.warning(f"Could not process or patch file '{file_path}': {e}")

            if not commit_files:
                return "AI fix resulted in no changes. Nothing to commit."

            # --- Commit changes back to Bitbucket ---
            commits_url = f"{self.base_url}/repositories/{self.workspace}/{self.repo_slug}/commits/{self.branch}"
            latest_commit_hash = requests.get(commits_url, headers=self.headers).json()['values'][0]['hash']

            commit_url = f"{self.base_url}/repositories/{self.workspace}/{self.repo_slug}/src"
            author_string = f"AI Fixer Bot <{self.bot_email}>"
            
            fields = {
                'branch': self.branch,
                'message': f"fix(ai): Automated remediation for branch '{self.branch}'",
                'author': author_string,
                'parents': latest_commit_hash
            }
            for path, content in commit_files.items():
                fields[path] = (path, content, 'text/plain')
            
            encoder = MultipartEncoder(fields=fields)
            
            post_headers = {
                'Content-Type': encoder.content_type,
                "Authorization": f"Bearer {self.access_token}"
            }
            
            response = requests.post(commit_url, data=encoder, headers=post_headers)
            response.raise_for_status()
            
            return f"Auto-fix successfully committed {len(commit_files)} file(s) to Bitbucket branch '{self.branch}'."

        except Exception as e:
            log.error(f"Bitbucket auto-fix error: {e}", exc_info=True)
            return f"Bitbucket auto-fix failed: {e}"



# import logging
# import json
# import requests
# import re
# import patch 
# from requests_toolbelt.multipart.encoder import MultipartEncoder

# log = logging.getLogger(__name__)

# class BitbucketAutoFixer:
#     def __init__(self, workspace: str, repo_slug: str, access_token: str, bot_email: str, branch: str, llm):
#         if not all([workspace, repo_slug, access_token, branch, llm]):
#             raise ValueError("All arguments for BitbucketAutoFixer must be provided.")
        
#         self.base_url = "https://api.bitbucket.org/2.0"
#         self.workspace = workspace
#         self.repo_slug = repo_slug
#         self.access_token = access_token
#         self.bot_email = bot_email or "ai-fixer@example.com"
#         self.branch = branch
#         self.llm = llm
#         self.headers = {"Authorization": f"Bearer {self.access_token}"}

#     def apply_fixes(self, fixes_json_string: str) -> str:
#         try:
#             fixes = json.loads(fixes_json_string)
#             if not isinstance(fixes, list) or not fixes:
#                 return "No valid fixes provided to apply."

#             commit_files = {}

#             for fix in fixes:
#                 file_path = fix.get("file")
#                 instruction = fix.get("fix")
#                 if not file_path or not instruction:
#                     continue

#                 log.info(f"BITBUCKET FIXER: Applying fix to '{file_path}': {instruction}")
                
#                 try:
#                     file_url = f"{self.base_url}/repositories/{self.workspace}/{self.repo_slug}/src/{self.branch}/{file_path}"
#                     response = requests.get(file_url, headers=self.headers)
#                     response.raise_for_status()
#                     original_content = response.text

#                     prompt = (
#                         "You are an expert programmer who creates code patches in the 'unified diff' format.\n"
#                         "Based on the original code and an instruction, generate ONLY the diff patch required to fix the code.\n"
#                         "Do not add any explanation, conversation, or markdown backticks.\n\n"
#                         f"INSTRUCTION: {instruction}\n\n"
#                         "--- ORIGINAL FILE CONTENT ---\n"
#                         f"{original_content}\n\n"
#                         "--- PATCH ---"
#                     )
                    
#                     patch_response = self.llm.invoke(prompt)
#                     patch_text = getattr(patch_response, 'content', str(patch_response)).strip()
                    
#                     if not patch_text:
#                         log.warning(f"LLM failed to generate a patch for {file_path}.")
#                         continue

#                     # --- START: CORRECTED PATCH LOGIC ---
#                     patch_set = patch.fromstring(patch_text.encode('utf-8'))
#                     if not patch_set:
#                         log.warning(f"Could not parse patch for {file_path}.")
#                         continue
                    
#                     patched_content_bytes = patch_set.apply(original_content.encode('utf-8'))
#                     if not patched_content_bytes:
#                          log.warning(f"Patch for {file_path} did not apply cleanly.")
#                          continue

#                     new_content = patched_content_bytes.decode('utf-8')
#                     # --- END: CORRECTED PATCH LOGIC ---

#                     if new_content.strip() != original_content.strip():
#                         commit_files[file_path] = new_content
#                     else:
#                         log.warning(f"BITBUCKET FIXER: LLM returned unchanged content for '{file_path}'.")

#                 except Exception as e:
#                     log.warning(f"Could not process or patch file '{file_path}': {e}")

#             if not commit_files:
#                 return "AI fix resulted in no changes. Nothing to commit."

#             commits_url = f"{self.base_url}/repositories/{self.workspace}/{self.repo_slug}/commits/{self.branch}"
#             latest_commit_hash = requests.get(commits_url, headers=self.headers).json()['values'][0]['hash']

#             commit_url = f"{self.base_url}/repositories/{self.workspace}/{self.repo_slug}/src"
#             author_string = f"AI Fixer Bot <{self.bot_email}>"
            
#             fields = {
#                 'branch': self.branch,
#                 'message': f"fix(ai): Automated remediation for branch '{self.branch}'",
#                 'author': author_string,
#                 'parents': latest_commit_hash
#             }
#             for path, content in commit_files.items():
#                 fields[path] = (path, content, 'text/plain')
            
#             encoder = MultipartEncoder(fields=fields)
            
#             post_headers = {
#                 'Content-Type': encoder.content_type,
#                 "Authorization": f"Bearer {self.access_token}"
#             }
            
#             response = requests.post(commit_url, data=encoder, headers=post_headers)
#             response.raise_for_status()
            
#             return f"Auto-fix successfully committed {len(commit_files)} file(s) to Bitbucket branch '{self.branch}'."

#         except Exception as e:
#             log.error(f"Bitbucket auto-fix error: {e}", exc_info=True)
#             return f"Bitbucket auto-fix failed: {e}"
