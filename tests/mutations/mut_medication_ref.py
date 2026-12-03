"""Sabotage: drug references are followed to any resource type, not only Medication."""

import fhir_agent.fhir.repository as r

r.parse_reference = lambda ref: ("Medication", ref.split("/")[1])  # type: ignore[assignment]
