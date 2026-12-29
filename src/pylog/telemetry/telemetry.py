# pylog/telemetry.py
import os

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
    OTLPMetricExporter,
)
from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
    OTLPSpanExporter,
)
from opentelemetry.instrumentation.system_metrics import (
    SystemMetricsInstrumentor,
)
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    MetricExporter,
    MetricExportResult,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry import propagate
from opentelemetry.baggage.propagation import W3CBaggagePropagator
from pylog.utils.baggage import (
    enrich_attributes_with_baggage,
    configure_baggage_fields_from_env,
)


import resource as _resource
from contextlib import contextmanager
import time as _time


OTEL_SERVICE_NAME = os.getenv("OTEL_SERVICE_NAME", "unknown-service")
OTEL_METRIC_EXPORT_INTERVAL_MS = int(
    os.getenv("OTEL_METRIC_EXPORT_INTERVAL_MS", "5000")
)

resource = Resource.create(attributes={SERVICE_NAME: OTEL_SERVICE_NAME})

tracerProvider = TracerProvider(resource=resource)
trace.set_tracer_provider(tracerProvider)

provider = trace.get_tracer_provider()

_meter_provider: MeterProvider | None = None
_system_metrics_instrumented = False


def configure_propagation() -> None:
    """Configure OpenTelemetry to use the W3C Baggage propagator.

    Sets the global text map propagator to W3CBaggagePropagator so that
    baggage values can be injected into outgoing requests and extracted
    from incoming requests through HTTP headers.

    Example:
        # Configure baggage propagation during application startup:
        configure_propagation()

        # Extract baggage from incoming request headers:
        extracted_context = propagate.extract(request.headers)

        # Attach the extracted context so baggage is available
        # throughout the current request:
        token = context.attach(extracted_context)

        try:
            # Application code can now access the extracted baggage.
            pass
        finally:
            context.detach(token)
    """

    propagate.set_global_textmap(W3CBaggagePropagator())


def get_tracer() -> object:
    if not isinstance(provider, TracerProvider):
        trace.set_tracer_provider(TracerProvider())
    return trace.get_tracer(__name__)


def add_traces_span_exporter(OTLP_Span_exporter_endpoint=None) -> None:
    if OTLP_Span_exporter_endpoint:
        processor = BatchSpanProcessor(
            OTLPSpanExporter(endpoint=OTLP_Span_exporter_endpoint)
        )
        provider.add_span_processor(  # ty:ignore[unresolved-attribute]
            processor
        )
        trace.set_tracer_provider(provider)


class SimpleConsoleMetricExporter(MetricExporter):
    DEFAULT_WATCHED = {
        "system.cpu.utilization",
        "system.memory.usage",
        "process.cpu.utilization",
        "process.runtime.cpython.memory",
    }

    def __init__(self, watched: set[str] | None = None, logger_factory=None):
        """Initialize the console metric exporter.

        Configures which metrics should be exported and initializes the
        internal state used to avoid printing duplicate metric values.

        The logger is created lazily using the provided logger_factory when
        the first metric needs to be emitted.
        """
        super().__init__()
        self.watched = watched
        self._last_printed: dict[tuple, str] = {}
        self._logger_factory = logger_factory
        self._logger = None

    def _get_logger(self):
        """Builds the logger on first use, not at construction time.
        Uses the logger_factory provided during exporter initialization to
        create the logger lazily. Once created, the same logger instance is
        reused for subsequent metric exports.
        """
        if self._logger is None and self._logger_factory is not None:
            self._logger = self._logger_factory()
        return self._logger

    def export(self, metrics_data, **kwargs) -> MetricExportResult:
        """Export collected OpenTelemetry metrics through the configured logger.

        Iterates over the resource metrics, scope metrics, and individual
        metrics in the provided ResourceMetrics object.
        """
        for resource_metrics in metrics_data.resource_metrics:
            service_name = resource_metrics.resource.attributes.get(
                "service.name", "unknown"
            )
            for scope_metrics in resource_metrics.scope_metrics:
                for metric in scope_metrics.metrics:
                    if (
                        self.watched is not None
                        and metric.name not in self.watched
                    ):
                        continue
                    self._print_metric(service_name, metric)
        return MetricExportResult.SUCCESS

    def _emit(
        self,
        key: tuple,
        message: str,
        attributes: dict | None = None,
        cpu_metrics: dict | None = None,
        memory_metrics: dict | None = None,
        application_metrics: dict | None = None,
        gpu_metrics: dict | None = None,
    ) -> None:
        """Emit a formatted metric message through the configured logger.

        Prevents duplicate metric messages from being emitted by comparing
        the current message with the previously emitted message for the
        same metric key.

        If a logger is available, the message and its associated metric data
        are sent through the logger. Otherwise, the message is printed
        directly to the console.
        """
        if self._last_printed.get(key) == message:
            return
        self._last_printed[key] = message

        logger = self._get_logger()
        if logger is not None:
            logger.info(
                message,
                eventName="MetricExport",
                attributes=attributes or {},
                cpu_metrics=cpu_metrics or {},
                memory_metrics=memory_metrics or {},
                application_metrics=application_metrics or {},
                gpu_metrics=gpu_metrics or {},
            )
        else:
            print(message)

    def _get_metric_category(self, metric_name: str) -> str:
        """Determine the category to which a metric belongs based on its name.

        Identifies whether a metric is related to CPU, memory, or general
        application metrics by checking its name.
        """
        metric_name = metric_name.lower()

        if "memory" in metric_name:
            return "memory_metrics"

        if "cpu" in metric_name:
            return "cpu_metrics"

        return "application_metrics"

    # Printing the Metrics in the human Readable format
    def _print_metric(self, service_name: str, metric) -> None:
        points = metric.data.data_points
        name = metric.name

        if name == "system.cpu.utilization":
            busy = [
                p.value
                for p in points
                if p.attributes.get("state") in ("user", "system")
            ]
            avg_busy_pct = (sum(busy) / len(busy)) * 100 if busy else 0
            per_core = {
                f"cpu_{p.attributes.get('cpu')}_{p.attributes.get('state')}": round(
                    p.value * 100, 2
                )
                for p in points
            }
            self._emit(
                (service_name, name),
                f"CPU usage: {avg_busy_pct:.1f}%",
                cpu_metrics={
                    "metric": name,
                    "system_cpu_utilization_pct": round(avg_busy_pct, 1),
                    **per_core,
                },
            )

        elif name == "system.memory.usage":
            values = {p.attributes.get("state"): p.value for p in points}
            used_gb = values.get("used", 0) / (1024**3)
            free_gb = values.get("free", 0) / (1024**3)
            self._emit(
                (service_name, name),
                f"Memory: {used_gb:.2f} GB used / {free_gb:.2f} GB free",
                memory_metrics={
                    "metric": name,
                    "used_gb": round(used_gb, 2),
                    "free_gb": round(free_gb, 2),
                },
            )

        elif name == "process.cpu.utilization":
            for p in points:
                self._emit(
                    (service_name, name),
                    f"Process CPU: {p.value * 100:.2f}%",
                    cpu_metrics={
                        "metric": name,
                        "process_cpu_utilization_pct": round(p.value * 100, 2),
                    },
                )

        elif name == "process.runtime.cpython.memory":
            values = {p.attributes.get("type"): p.value for p in points}
            rss_mb = values.get("rss", 0) / (1024**2)
            self._emit(
                (service_name, name),
                f"Process memory (RSS): {rss_mb:.1f} MB",
                memory_metrics={"metric": name, "rss_mb": round(rss_mb, 1)},
            )

        elif points and hasattr(points[0], "bucket_counts"):
            for p in points:
                attrs = dict(p.attributes)
                job_id = attrs.pop("job_id", None)
                operation_name = attrs.pop("operation", None)
                label = f"{name}" + (f" [job={job_id}]" if job_id else "")

                avg = p.sum / p.count if p.count else 0
                key = (service_name, name, job_id)
                metric_data = {
                    "metric": name,
                    "count": p.count,
                    "avg": round(avg, 3),
                    "min": round(p.min, 3),
                    "max": round(p.max, 3),
                }
                metric_category = self._get_metric_category(name)
                self._emit(
                    key,
                    f"{label}: count={p.count}, avg={avg:.3f}, min={p.min:.3f}, max={p.max:.3f}",
                    **{
                        metric_category: metric_data,
                    },
                    attributes={
                        "job_id": job_id,
                        "operation_name": operation_name,
                    },
                )

        elif hasattr(metric.data, "aggregation_temporality"):
            for p in points:
                attrs = dict(p.attributes)
                job_id = attrs.pop("job_id", None)
                operation_name = attrs.pop("operation", None)
                label = f"{name}" + (f" [job={job_id}]" if job_id else "")
                key = (service_name, name, job_id)
                metric_data = {
                    "metric": name,
                    "value": p.value,
                }
                metric_category = self._get_metric_category(name)
                self._emit(
                    key,
                    f"{label}: {p.value}",
                    **{
                        metric_category: metric_data,
                    },
                    attributes={
                        "job_id": job_id,
                        "operation_name": operation_name,
                    },
                )

    # Forcing that nothing left in the exporter
    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    # It ensures that the last minute data is out of the exporter
    def shutdown(self, timeout_millis: float = 30_000, **kwargs) -> None:
        pass


# Metrics exporter , periodic exporter  if endpoint is provided then export there else print on console
def add_metric_exporter(
    OTLP_Metric_exporter_endpoint=None,
    watched: set[str] | None = None,
    service_name: str | None = None,
    logger_factory=None,
) -> MeterProvider:
    """Configure and register the OpenTelemetry metric exporter.

    Creates a MeterProvider with a PeriodicExportingMetricReader to
    periodically collect and export application metrics.

    If an OTLP metric exporter endpoint is provided, metrics are exported
    to the configured endpoint. Otherwise, metrics are exported through
    SimpleConsoleMetricExporter.
    """
    global _meter_provider
    configure_baggage_fields_from_env()

    metric_resource = Resource.create(
        attributes={SERVICE_NAME: service_name or OTEL_SERVICE_NAME}
    )

    print("OpenTelemetry metric resource attributes:")
    print(metric_resource.attributes)

    if OTLP_Metric_exporter_endpoint:
        reader = PeriodicExportingMetricReader(
            OTLPMetricExporter(endpoint=OTLP_Metric_exporter_endpoint),
            export_interval_millis=OTEL_METRIC_EXPORT_INTERVAL_MS,
        )
    else:
        reader = PeriodicExportingMetricReader(
            SimpleConsoleMetricExporter(
                watched=watched, logger_factory=logger_factory
            ),
            export_interval_millis=OTEL_METRIC_EXPORT_INTERVAL_MS,
        )

    _meter_provider = MeterProvider(
        resource=metric_resource, metric_readers=[reader]
    )
    metrics.set_meter_provider(_meter_provider)
    return _meter_provider


class BaggageInstrument:
    def __init__(self, instrument):
        """Initialize a wrapper around an OpenTelemetry metric instrument.

        Stores the original metric instrument so that its operations can be
        wrapped to automatically enrich metric attributes with OpenTelemetry
        baggage values.

        Args:
            instrument: An OpenTelemetry metric instrument, such as a Counter,
                UpDownCounter, or Histogram.

        Example:
            # Create an OpenTelemetry counter:
            meter = get_meter("auth-service")
            counter = meter.create_counter("auth.login.count")
            # Wrap the counter with BaggageInstrument:
            baggage_counter = BaggageInstrument(counter)
            # Metric operations can now automatically include baggage values.
            baggage_counter.add(1)
        """
        self._instrument = instrument

    def add(self, amount, attributes=None, context=None):
        enriched_attributes = enrich_attributes_with_baggage(attributes)

        self._instrument.add(
            amount,
            attributes=enriched_attributes,
            context=context,
        )

    def record(self, amount, attributes=None, context=None):
        """Record a measurement with baggage-enriched attributes.

        Retrieves the configured baggage values from the current OpenTelemetry
        context and adds them to the provided attributes before forwarding the
        measurement to the underlying instrument.

        Args:
            amount: Numeric value to record.
            attributes: Optional attributes associated with the measurement.
                Existing attribute values take precedence over baggage values.
            context: Optional OpenTelemetry context used for the measurement.

        Example:
            # Assume the current baggage contains:
            # pipeline.run.id = "run-123"
            histogram.record(
                250,
                attributes={"operation": "image-processing"},
            )

            # The underlying instrument receives:
            # {
            #     "operation": "image-processing",
            #     "pipeline_run_id": "run-123",
            # }
        """
        enriched_attributes = enrich_attributes_with_baggage(attributes)

        self._instrument.record(
            amount,
            attributes=enriched_attributes,
            context=context,
        )

    def __getattr__(self, name):
        """Delegate attribute access to the wrapped OpenTelemetry instrument.
        If an attribute or method is not found on this wrapper, retrieve it
        from the underlying instrument. This allows the wrapper to expose
        the original instrument's functionality without implementing every
        method itself.
        """
        return getattr(self._instrument, name)


class BaggageMeter:
    def __init__(self, meter):
        """Initialize a wrapper around an OpenTelemetry meter.

        Stores the original meter so that metric instrument creation methods
        can be wrapped to automatically enrich measurement attributes with
        configured OpenTelemetry baggage values.

        Args:
            meter: An OpenTelemetry Meter instance to wrap.

        Example:
            original_meter = metrics.get_meter("auth-service")
            baggage_meter = BaggageMeter(original_meter)

            # Instruments created through baggage_meter will be wrapped.
            counter = baggage_meter.create_counter("auth.login.count")
        """
        self._meter = meter

    def __getattr__(self, name):
        """Delegate meter attributes and wrap metric instrument creation methods."""
        attribute = getattr(self._meter, name)

        if name in {
            "create_counter",
            "create_up_down_counter",
            "create_histogram",
        }:

            def create_instrument(*args, **kwargs):
                instrument = attribute(*args, **kwargs)
                return BaggageInstrument(instrument)

            return create_instrument

        return attribute


# Helper functions
def get_meter(name: str | None = None) -> BaggageMeter:
    """Public entrypoint for app code — returns a Meter bound to the
    shared MeterProvider, using OTEL_SERVICE_NAME as the default scope name."""
    meter = metrics.get_meter(name or OTEL_SERVICE_NAME)
    return BaggageMeter(meter)


def get_meter_provider() -> MeterProvider | None:
    return _meter_provider


def force_flush_metrics(timeout_millis: int = 5000) -> None:
    """Immediately export current metric values instead of waiting for the
    periodic interval — useful for per-item progress visibility."""
    if _meter_provider is not None:
        _meter_provider.force_flush(timeout_millis)


def enable_system_metrics(config: dict | None = None) -> None:
    """Registers OS/process-level metrics (CPU, memory, GC) on the shared
    provider. Safe to call more than once — only instruments on the first call."""
    global _system_metrics_instrumented
    if _system_metrics_instrumented:
        return

    default_config = {
        "process.runtime.cpython.memory": ["rss", "vms"],
        "process.cpu.utilization": None,
        "process.runtime.cpython.gc_count": None,
        "system.cpu.utilization": ["idle", "user", "system"],
        "system.memory.usage": ["used", "free", "cached"],
    }
    SystemMetricsInstrumentor(config=config or default_config).instrument()
    _system_metrics_instrumented = True


def get_process_resource_usage() -> tuple[float, int]:
    """Returns (cumulative CPU seconds, current RSS in bytes) for this process."""
    usage = _resource.getrusage(_resource.RUSAGE_SELF)
    cpu_seconds = usage.ru_utime + usage.ru_stime
    rss_bytes = usage.ru_maxrss * 1024  # ru_maxrss is KB on Linux
    return cpu_seconds, rss_bytes


@contextmanager
def track_resource_usage():
    """Context manager yielding a dict that's filled in with resource-usage
    deltas once the `with` block exits.

    Usage:
        with track_resource_usage() as usage:
            do_the_work()
        # usage now has cpu_seconds, rss_bytes, wall_seconds, cpu_percent
    """
    cpu_start, _ = get_process_resource_usage()
    wall_start = _time.perf_counter()
    usage: dict = {}
    try:
        yield usage
    finally:
        cpu_end, rss_bytes = get_process_resource_usage()
        wall_seconds = _time.perf_counter() - wall_start
        cpu_seconds = cpu_end - cpu_start
        usage["cpu_seconds"] = cpu_seconds
        usage["rss_bytes"] = rss_bytes
        usage["wall_seconds"] = wall_seconds
        usage["cpu_percent"] = (
            (cpu_seconds / wall_seconds) * 100 if wall_seconds > 0 else 0.0
        )
