import os
import requests
import logging

log = logging.getLogger(__name__)

class BitbucketAgent:
    def __init__(self, get_setting_func):
        self.get_setting = get_setting_func
        self.base_url = "https://api.bitbucket.org/2.0"
        self.workspace = self.get_setting("BITBUCKET_WORKSPACE")
        self.repo_slug = self.get_setting("BITBUCKET_REPO_SLUG")
        # We now use a single access token instead of a username/password
        self.access_token = self.get_setting("BITBUCKET_ACCESS_TOKEN")

    def get_commit_diff(self, commit_sha: str) -> str:
        """ Fetches the diff for a specific commit from the Bitbucket API. """
        if not all([self.workspace, self.repo_slug, self.access_token]):
            log.error("Bitbucket settings (workspace, repo_slug, access_token) are not configured.")
            return ""

        url = f"{self.base_url}/repositories/{self.workspace}/{self.repo_slug}/diff/{commit_sha}"
        
        try:
            # Use Bearer Token authentication with the Access Token
            headers = {
                "Authorization": f"Bearer {self.access_token}"
            }
            response = requests.get(url, headers=headers, timeout=20)
            response.raise_for_status()
            return f"--- a/diff\n+++ b/diff\n{response.text}"
        except requests.exceptions.RequestException as e:
            log.error(f"Failed to fetch diff from Bitbucket for commit {commit_sha}: {e}")
            return ""


