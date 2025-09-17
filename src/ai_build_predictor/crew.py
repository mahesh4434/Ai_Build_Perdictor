from __future__ import annotations
from crewai import Agent, Task, Crew, Process, LLM
import logging
from typing import Any, Dict, Optional
import re

log = logging.getLogger(__name__)


class AiBuildPredictorWithAgents:
    """
    CrewAI pipeline that analyses a git diff, predicts build SUCCESS/FAILURE,
    and suggests remediation steps.
    """

    def __init__(
        self,
        api_key: str,
        llm_model_name: Optional[str] = None,
        model_name: Optional[str] = None,
        temperature: float = 0.5,
    ) -> None:
        base_name = model_name or llm_model_name or "gemini-pro"

        full_name = (
            base_name
            if base_name.lower().startswith("gemini/")
            else f"gemini/{base_name}"
        )

        self.llm = LLM(
            model=full_name,
            temperature=temperature,
            api_key=api_key,
        )
        log.info("CrewAI LLM initialised with model=%s, temp=%s", full_name, temperature)

    def _build_crew(self) -> Crew:
        # Agent 1: The Technical Auditor
        # Finds all potential issues, including hard policy violations.
        diff_analyzer = Agent(
            role="Universal Git Diff Auditor",
            goal="""
                You are a master static analysis engine. Your highest priority is to be **exhaustive**. You must scan the entire diff and report **ALL** issues you find. Your reasoning MUST follow the priority order in the rulebook.

                **Severity Rulebook & Priority Order:**

                **1. High Severity: Syntax & Config Errors (Check First)**
                   - Any change that makes the code syntactically incorrect (e.g., missing quotes, invalid keywords, bad indentation).
                   - Any violation of a hard technical policy (e.g., invalid IPv4 CIDR range).

                **2. High Severity: Logical & Schema Errors (Check Second)**
                   - **Terraform Duplicate Resource:** A `resource` block's type and name together must be unique. If you see two `resource "google_compute_firewall" "allow_http_https"` blocks, this is a high-severity 'Duplicate Resource' error.
                   - **Terraform Variable Mismatch:** A `.tfvars` file uses a variable name (e.g., `zones`) that does not match the declaration in a `.tf` file (e.g., `variable "zone" {}`). This is a high-severity logical error.

                **3. Medium Severity: Security & Major Risks (Check Third)**
                   - If the code is correct, check for security risks (e.g., hard-coded secrets, firewall open to `0.0.0.0/0`).

                **4. Low Severity: Style & Best Practices (Check Last)**
                   - Finally, check for non-breaking style issues.

                Your final output MUST be a machine-readable JSON list of all findings:
                `[{file, line, category, severity, description}]`
            """,
            backstory="You are an extremely precise analysis tool that thinks like a compiler first, then a senior engineer.",
            llm=self.llm,
            verbose=True,
            allow_delegation=False,
        )


        # Agent 2: The Intelligent Forecaster
        # Makes a final decision based on the severity of the findings.
        forecaster = Agent(
           role="Build Status Forecaster",
           goal="""
                You will receive a structured list of risks from the Auditor. Your decision-making is governed by one simple, powerful rule: the SEVERITY of the risks.
                - If the list contains ANY 'high' severity risks (e.g., syntax errors, invalid configurations), you MUST predict `FAILURE`. The reason should state the most critical error.
                - If the list contains ONLY 'medium' and/or 'low' severity risks (e.g., opening a new port), you MUST predict `SUCCESS`.
                - For a `SUCCESS` prediction, your reason MUST summarize the non-critical warnings that were found, for example: "Build is predicted to succeed, but please review the following warnings: A new port was opened and a non-specific agent is used."
                - Your final output must be exactly: Status: <SUCCESS|FAILURE> and on the next line, Reason: <your detailed reason>.
           """,
           backstory="You are a pragmatic SRE lead. You only stop a build if you are certain it will break. For everything else, you trust your developers but leave clear warnings for them to review.",
           llm=self.llm,
           verbose=True,
           allow_delegation=False,
        )

        advisor = Agent(
            role="Actionable Fix Advisor",
  
            goal="""
                You will receive a structured list of risks. Your task is to provide a clear path to remediation.

                **Your Decision Logic:**
                1.  For straightforward syntax errors (e.g., missing quotes, typos in keywords), provide a direct, one-sentence fix instruction.
                2.  **For ambiguous errors where you cannot know the user's intent, your "fix" MUST be a clear question for the user.**
                    -   **Example 1 (Invalid CIDR):** If a CIDR range is invalid (e.g., /33), your fix must be: "Ask the user to provide a valid CIDR prefix (0-32) for this IP range."
                    -   **Example 2 (Naming Conflict):** If there is a duplicate resource name, your fix must be: "Ask the user to provide a unique name for the duplicate resource."
                
                Your FINAL and ONLY output MUST be a machine-readable JSON array of fixes or questions:
                `[ { "file": "path/to/file", "fix": "Your fix instruction or question for the user." } ]`
                DO NOT include any preamble or explanatory text.
            """,
            
            backstory="You are a helpful senior developer. You provide direct solutions for simple errors, but you are smart enough to ask for clarification when the user's intent is unclear.",
            llm=self.llm,
            verbose=True,
            allow_delegation=False,
        )


        # --- TASKS ---
        diff_task = Task(
            description="Analyze the git diff in {git_diff} and produce a structured list of all potential issues according to your goal.",
            agent=diff_analyzer,
            expected_output="A structured list of all technical risks and policy violations.",
        )

        forecast_task = Task(
            description="Receive the structured list of risks. Apply your strict, severity-based rules to determine the final build Status and provide a clear Reason.",
            agent=forecaster,
            context=[diff_task],
            expected_output="status_and_reason",
        )

        advice_task = Task(
            description="Receive the structured list of risks and provide actionable fixes for all high and medium severity issues.",
            agent=advisor,
            context=[diff_task],
            expected_output="fix_list",
        )

        return Crew(
            agents=[diff_analyzer, forecaster, advisor],
            tasks=[diff_task, forecast_task, advice_task],
            process=Process.sequential,
            verbose=True,
        )


    def run(self, git_diff: str) -> Dict[str, Any]:
        # This builds the crew with all its tasks
        crew_instance = self._build_crew()
        log.info("Crew kickoff – diff preview: %s…", git_diff[:120])

        try:
            # Execute the crew
            raw_output = crew_instance.kickoff(inputs={"git_diff": git_diff})
        except Exception as exc:
            log.exception("Crew execution failed")
            return {
                "prediction_status": "ERROR",
                "prediction_summary_and_risks": f"Crew error: {exc}",
                "developer_recommendations": "n/a",
                "raw_crew_kickoff_result": str(exc),
            }

        forecast_output = ""
        fix_recommendations = ""

        defined_tasks = crew_instance.tasks
        task_outputs = raw_output.tasks_output

        # Safely combine definitions and outputs, using str() to get the result
        for defined_task, output in zip(defined_tasks, task_outputs):
            if defined_task.expected_output == "status_and_reason":
                # Use str(output) to get the task's final string result
                forecast_output = str(output)
            elif defined_task.expected_output == "fix_list":
                # Use str(output) here as well
                fix_recommendations = str(output)
        
        log.info("Forecast raw output:\n%s", forecast_output)
        log.info("Fixes raw output:\n%s", fix_recommendations)

        # Use regex to safely extract status and reason
        status_match = re.search(r"(?i)status\s*:\s*(SUCCESS|FAILURE)", forecast_output)
        reason_match = re.search(r"(?i)reason\s*:\s*(.+)", forecast_output, re.DOTALL)

        status = status_match.group(1).upper() if status_match else "UNKNOWN"
        reason = reason_match.group(1).strip() if reason_match else "No reason provided."

        if not fix_recommendations or fix_recommendations.strip() in ["[]", ""]:
            fix_recommendations = "No high/medium severity issues found to fix."

        return {
            "prediction_status": status,
            "prediction_summary_and_risks": reason,
            "developer_recommendations": fix_recommendations,
            "raw_crew_kickoff_result": str(raw_output),
        }
