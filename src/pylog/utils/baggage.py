import os
from collections.abc import Mapping

from opentelemetry import baggage


_baggage_fields: dict[str, str] = {}


def configure_baggage_fields(
    baggage_fields: Mapping[str, str],
) -> None:
    """Configure baggage keys and their corresponding log attribute names.

    This mapping determines which baggage values should be extracted from
    the current OpenTelemetry context and added to log or metric attributes.

    Args:
        baggage_fields: A mapping where keys represent OpenTelemetry baggage
            names and values represent the corresponding attribute names.

    Example:
        configure_baggage_fields({
            "pipeline.run.id": "pipeline_run_id",
            "project.id": "project_id",
        })

        If the current baggage contains:
            pipeline.run.id = "run-123"

        The enriched attributes will contain:
            pipeline_run_id = "run-123"
    """
    global _baggage_fields
    _baggage_fields = dict(baggage_fields)


def configure_baggage_fields_from_env() -> None:
    """Configure baggage field mappings using the OTEL_BAGGAGE_FIELDS environment variable.

    Reads baggage keys and their corresponding log attribute names from the
    OTEL_BAGGAGE_FIELDS environment variable and stores the mapping using
    configure_baggage_fields().

    The environment variable should contain semicolon-separated entries,
    with each entry following the format:
        baggage_key:attribute_name

    Example:
        OTEL_BAGGAGE_FIELDS="pipeline.run.id:pipeline_run_id;project.id:project_id"

    This configures the following mappings:
        pipeline.run.id -> pipeline_run_id
        project.id -> project_id

    Raises:
        ValueError: If an entry does not contain a valid baggage key and
            attribute name separated by a colon.
    """
    raw_fields = os.getenv("OTEL_BAGGAGE_FIELDS", "")
    baggage_fields: dict[str, str] = {}

    for field in raw_fields.split(";"):
        field = field.strip()

        if field:
            baggage_key, separator, attribute_name = field.partition(":")

            if (
                not separator
                or not baggage_key.strip()
                or not attribute_name.strip()
            ):
                raise ValueError(f"Invalid OTEL_BAGGAGE_FIELDS entry: {field}")

            baggage_fields[baggage_key.strip()] = attribute_name.strip()

    configure_baggage_fields(baggage_fields)


def enrich_attributes_with_baggage(
    attributes: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Enrich the provided attributes with values from the current OpenTelemetry baggage.

    Retrieves baggage values using the mappings configured through
    configure_baggage_fields() and adds them to the provided attributes.

    Existing attributes are preserved. If an attribute name already exists,
    its existing value takes precedence over the baggage value.

    Args:
        attributes: Optional mapping of existing log or metric attributes
            to which baggage values should be added.

    Returns:
        A dictionary containing the original attributes along with the
        configured baggage values.

    Example:
        # Configure baggage mapping:
        configure_baggage_fields({
            "pipeline.run.id": "pipeline_run_id",
        })

        # Existing attributes:
        attributes = {"operation": "batch-straighten"}

        # If the current baggage contains:
        # pipeline.run.id = "run-123"

        enriched = enrich_attributes_with_baggage(attributes)

        # Result:
        {
            "operation": "batch-straighten",
            "pipeline_run_id": "run-123",
        }
    """
    enriched_attributes = dict(attributes or {})

    for baggage_key, attribute_name in _baggage_fields.items():
        baggage_value = baggage.get_baggage(baggage_key)

        if baggage_value is not None:
            enriched_attributes.setdefault(attribute_name, baggage_value)

    return enriched_attributes
