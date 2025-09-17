# File: src/ai_build_predictor/tools/github_agent.py
import requests
import logging

log = logging.getLogger(__name__)

class GitHubAgent:
    def __init__(self, get_setting_func):
        # We pass in the get_setting function to keep this module independent
        self.get_setting = get_setting_func
        self.repo_owner = self.get_setting("GITHUB_REPO_OWNER")
        self.repo_name = self.get_setting("GITHUB_REPO_NAME")
        self.token = self.get_setting("GITHUB_TOKEN")
        self.api_base = f"https://api.github.com/repos/{self.repo_owner}/{self.repo_name}"

    def get_commit_diff(self, commit_sha: str) -> str:
        """ Fetches the diff for a specific commit from the GitHub API. """
        if not all([self.repo_owner, self.repo_name, self.token]):
            log.error("GitHub settings (owner, repo, token) are not configured.")
            return ""

        headers = {
            "Authorization": f"token {self.token}",
            "Accept": "application/vnd.github.v3.diff"
        }
        url = f"{self.api_base}/commits/{commit_sha}"

        try:
            response = requests.get(url, headers=headers, timeout=20)
            response.raise_for_status()
            # GitHub diff format is slightly different, we just return the text
            return f"--- a/diff\n+++ b/diff\n{response.text}"
        except requests.exceptions.RequestException as e:
            log.error(f"Failed to fetch diff from GitHub for commit {commit_sha}: {e}")
            return ""