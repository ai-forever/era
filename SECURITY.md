# Reporting a security issue privately

For a public release, open its original GitHub repository and choose **Security → Advisories → Report a vulnerability**. Use the private form on that repository. Include the exact Era version, affected component and a minimal example using invented data. Keep keys, database dumps, user instructions and personal information out of the report. Never post incident details in a public issue or discussion.

For a privately distributed kit, use the same private support channel through which your organization received it. If that channel is unavailable or the private form is missing, contact the distributor privately to request a confidential route before sharing technical details.

Maintainers check the [private reporting setting](https://docs.github.com/en/rest/repos/repos#check-if-private-vulnerability-reporting-is-enabled-for-a-repository) in the release job, verify the form from a contributor account and designate a maintainer to review reports. A disabled or unreadable setting blocks publication. Local tests cannot establish the setting on a remote repository.

## Scope and support

The current development release is experimental. Include installation type and platform in reports. Before a public release, designate a primary responder and a backup, test receipt of a harmless private message from an ordinary contributor, and confirm the response targets with both responders. The proposed targets are acknowledgement within 48 hours and an initial assessment within five business days. Upgrade compatibility does not promise maintenance of previous builds.
