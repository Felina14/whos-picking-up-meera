// AgentCore Policy (Cedar) on the front office Gateway. Rendered by deploy.py:
// {{GATEWAY_ARN}} and {{HARNESS_ROLE}} are filled in at deploy time.

// 1. Fail closed: only the harness role, and only these six tools.
permit(
  principal == AgentCore::IamEntity::"{{HARNESS_ROLE}}",
  action in [
    AgentCore::Action::"frontdesk___report_absence",
    AgentCore::Action::"frontdesk___school_events",
    AgentCore::Action::"frontdesk___request_pickup_change",
    AgentCore::Action::"frontdesk___transfer_to_human"
  ],
  resource == AgentCore::Gateway::"{{GATEWAY_ARN}}"
);

// 2. Bus timetable by route number only, so a child's name or class can't be smuggled in.
permit(
  principal == AgentCore::IamEntity::"{{HARNESS_ROLE}}",
  action == AgentCore::Action::"frontdesk___bus_timetable",
  resource == AgentCore::Gateway::"{{GATEWAY_ARN}}"
)
when { ["R2", "R7", "R9", "r2", "r7", "r9"].contains(context.input.route) };

// 3. Private answers: only the three question types, and they always go to the registered phone.
permit(
  principal == AgentCore::IamEntity::"{{HARNESS_ROLE}}",
  action == AgentCore::Action::"frontdesk___send_private_answer_to_guardian",
  resource == AgentCore::Gateway::"{{GATEWAY_ARN}}"
)
when { ["whereabouts", "dismissal_time", "pickup_status"].contains(context.input.question_type) };
