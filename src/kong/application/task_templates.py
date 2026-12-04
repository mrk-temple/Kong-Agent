"""One bounded host template. Users select paths, not precomputed answers."""
from kong.application.contracts import AppError
from kong.completion_contracts import ArtifactRequirement, CompletionContract, CsvAggregate, JsonField
from kong.runtime.completion import csv_rows, stable_bytes


def prepare_run(body, workspace):
    template = body.task_template
    if template is None:
        return body
    if body.intent != "task" or body.acceptance or body.completion_contract:
        raise AppError("template_conflict", "CSV 模板用于完成任务，不能混用其他验收条件。", 422)
    source, target = template.source, template.target
    try:
        if workspace.resolve(source) == workspace.resolve(target):
            raise ValueError("Source and target must differ")
        if not target.lower().endswith(".json"):
            raise ValueError("JSON output required")
        csv_rows(stable_bytes(workspace, source))
    except (OSError, ValueError, UnicodeError):
        raise AppError("template_input", "请选择工作区内有效的 CSV 源文件及不同的 JSON 输出文件。", 422) from None
    contract = CompletionContract(version=2, family="data", protected_paths=[source], required_reads=[source],
        artifacts=[ArtifactRequirement(id="summary", path=target, format="json", require_readback=True,
            json_fields=[JsonField(name="row_count", type="integer")], additional_keys=False)],
        aggregates=[CsvAggregate(id="row_count", source=source, artifact_id="summary", field="row_count", operation="count")])
    return body.model_copy(update={"completion_contract": contract})
