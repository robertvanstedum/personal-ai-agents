"""Pinned Spec 54 decision excerpt. No portal imports: CoS and MC both call this."""
import os


DECISION_EXCERPT = {'content': 'Build the direct route for Guild Workshop and Chief of Staff (CoS) first. Use a durable '
            'record of what must be delivered at the source and an independent receipt record at each '
            'consumer. The owner can direct work once, change direction and reconstruct the outcome '
            'later. Success means fewer interventions by the owner, including fewer requests to move '
            'files between agents.\n'
            '\n'
            '[Paper 53](53_Where_Kafka_Belongs_in_MiniMoi_Guild_and_Chief_of_Staff_v0.1.pdf) supplies '
            'the decision context. [Spec '
            '51](51_KAFKA_EVENT_BACKBONE_AND_MINIMOI_IMPACT_v0.1_2026-12-15.md) is parked. No external '
            'broker, Kafka Connect or Debezium in the 1.3 path. Prototype Lab remains on hold. Revisit a '
            'read-only experiment only if independent consumers need ordered replay on different '
            'recovery schedules and direct delivery proves inadequate. Cost and support time must have '
            'an agreed limit first.',
 'section': 'Decision',
 'source': '54_DURABLE_WORK_AGENT_HANDOFFS_AND_NOTIFICATIONS_v0.1_2026-12-15.md',
 'source_sha256': '392cf23faba990bde18511449e9c63a7407af938a2cec5bbd278f1080b1e6dba'}


def scope_fields(data, initiative_id, *, env, cos_read=False):
    if os.environ.get('MINIMOI_HANDOFF_13') != '1':
        return {}
    if not isinstance(data, dict) or initiative_id != 'INIT-2026-0024' or data.get('initiative_id') != initiative_id:
        return {}
    if cos_read:
        # The CoS scheduler has no MC tools or card authority.
        eligible = (os.getenv("MINIMOI_ENV") == "staging" and os.getenv("MINIMOI_ROLE") == "standby"
                    and os.getenv("COS_STORE_ENVIRONMENT") == "dev"
                    and os.getenv("PARTNERSHIP_ENVIRONMENT") == "dev"
                    and os.getenv("BASE_URL") == "https://dev.minimoi.ai")
    else:
        from core.mc_tools import card_reads
        eligible = card_reads.enabled()
    if (eligible and env == 'dev' and (data.get('metadata') or {}).get('source') == 'staging snapshot'):
        return {'decision_excerpt': dict(DECISION_EXCERPT),
                'record_limit': 'Pinned Spec 54 decision excerpt, kept separate from the snapshot bytes. '
                                'It is not deployment evidence and it is not the whole initiative.'}
    return {'record_limit': 'This read does not include the later Spec 54 decision. Absence here is not a decision.'}
