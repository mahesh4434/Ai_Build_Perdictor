

# GitLab Webhook Configuration

This guide explains how to configure a GitLab webhook to trigger the AI Build Forecaster whenever new code is pushed to your repository. This connection is the critical first step in the automation workflow.

-----

### \#\# Prerequisites

Before you begin, ensure the following conditions are met:

1.  The AI Build Forecaster application is running on your server (`devops-server`).
2.  Your GitLab instance can send network requests to your application server. Since `172.20.3.42` is a private IP address, your GitLab server must be on the same network.

-----

### \#\# Setup Instructions

Follow these steps precisely in your GitLab project's settings.

1.  **Navigate to Webhooks**

      * In your GitLab project, go to the left-hand navigation pane.
      * Click on **Settings \> Webhooks**.

2.  **Add New Webhook**

      * Click the **Add new webhook** button to open the configuration form.

3.  **Enter the URL**

      * In the **URL** field, paste the exact URL of your running application's webhook endpoint:
        ```
        http://172.20.3.42:5090/gitlab-webhook
        ```

4.  **Configure the Trigger**

      * Under the "Trigger" section, uncheck all boxes except for **Push events**.
      * You can leave the branch filter set to "All branches" or specify branches like `main`, `develop`, etc., if you prefer.

5.  **Disable SSL Verification**

      * This is a **critical step**. Because your URL uses `http` and an IP address, SSL will fail.
      * Scroll down and **uncheck** the box that says **Enable SSL verification**.

6.  **Save the Webhook**

      * Click the **Add webhook** button at the bottom of the page.

-----

### \#\# Verification

After creating the webhook, you must test it to confirm the connection is working.

1.  **Find Your Webhook**

      * On the same page, scroll down to the "Project Webhooks" list. You should see the webhook you just created.

2.  **Send a Test Event**

      * Click the **Test** button next to your webhook.
      * From the dropdown menu that appears, select **Push events**.

3.  **Check the Result**

      * GitLab will send a sample push event to your application.
      * You should see a green success message at the top of the page, like **"Hook executed successfully: HTTP 200"**.
      * Finally, check the AI Build Forecaster dashboard in your browser. You should see a new entry appear, created by the sample data from the test push.

If the test is successful, your integration is complete. The system will now automatically analyze all future commits pushed to the configured branches.
