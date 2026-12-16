"""Task orchestration: plan -> governed execution loop -> independent verification -> report.

Design notes
* Planning, execution and verification are separate phases with separate records.
* The model proposes actions as JSON; every proposal is untrusted and passes through
  ``tools.registry.prepare`` (validation + sandbox) and ``governance.policy.decide``.
* A task only completes if the deterministic verifier passes. The model saying "done"
  is never sufficient.
* All state lives in the database so a task can be resumed after a restart.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from hub.agents import service as agents
from hub.core.audit import audit
from hub.core.events import bus
from hub.core.settings_store import get_setting
from hub.core.timeutil import utcnow
from hub.database.models import Agent, Task, TaskStep, ToolDefinition
from hub.database.session import session_scope
from hub.governance import approvals, policy
from hub.memory import service as memory
from hub.providers import router
from hub.providers.base import ChatMessage, ChatOptions, ProviderError
from hub.providers.router import NoModelAvailable
from hub.tools import registry as tools

log = logging.getLogger(__name__)

ACTIVE = ("pending", "planning", "running", "awaiting_approval", "verifying")
TERMINAL = ("completed", "failed", "cancelled")
OBSERVATION_CHARS = 6000


class TaskFailed(Exception):
    pass


# --------------------------------------------------------------------------- serialisation
def step_dict(s: TaskStep) -> dict[str, Any]:
    return {"id": s.id, "task_id": s.task_id, "index": s.index, "kind": s.kind,
            "description": s.description, "thought": s.thought, "tool_name": s.tool_name,
            "tool_args": s.tool_args, "status": s.status, "result": s.result,
            "verification": s.verification, "error": s.error, "approval_id": s.approval_id,
            "started_at": s.started_at.isoformat() if s.started_at else None,
            "finished_at": s.finished_at.isoformat() if s.finished_at else None}


def task_dict(t: Task, with_steps: bool = False) -> dict[str, Any]:
    d = {"id": t.id, "objective": t.objective, "agent_id": t.agent_id, "provider_id": t.provider_id,
         "model_name": t.model_name, "autonomy_mode": t.autonomy_mode, "status": t.status,
         "plan": t.plan, "report": t.report, "verification": t.verification, "error": t.error,
         "resumable": t.resumable, "max_steps": t.max_steps, "attempt": t.attempt,
         "created_at": t.created_at.isoformat(),
         "started_at": t.started_at.isoformat() if t.started_at else None,
         "finished_at": t.finished_at.isoformat() if t.finished_at else None}
    if with_steps:
        d["steps"] = [step_dict(s) for s in t.steps]
    return d


def _publish_task(t: Task) -> None:
    bus.publish("task.updated", task_dict(t))


def _publish_step(s: TaskStep) -> None:
    bus.publish("step.updated", step_dict(s))


# --------------------------------------------------------------------------- JSON protocol
def parse_json_object(text: str) -> dict[str, Any]:
    """Extract the first JSON object from model output (tolerates code fences and chatter)."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        obj = json.loads(t)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    start = t.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(t)):
            c = t[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
            elif c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(t[start : i + 1])
                        if isinstance(obj, dict):
                            return obj
                    except json.JSONDecodeError:
                        break
                    break
        start = t.find("{", start + 1)
    raise ValueError("no JSON object found in model output")


def _tool_catalog(agent: Agent | None) -> str:
    names = agent.tools if agent else []
    return "\n".join(tools.TOOLS[n].prompt_signature() for n in names if n in tools.TOOLS) or "(no tools)"


def _skills_block(agent: Agent | None) -> str:
    names = set(agent.tools if agent else [])
    if not names & {"skill_view", "skills_list"}:
        return ""
    from hub.core.settings_store import get_setting
    from hub.skills import service as skills
    idx = skills.index(set(get_setting("disabled_skills") or []))
    if not idx:
        return ""
    out = ("\nSkills (reusable procedures). If one matches the objective, load it with skill_view "
           "first and follow it:\n" + idx)
    if "skill_manage" in names:
        out += ("\nIf you work out a reusable, non-obvious procedure, save it with skill_manage "
                "(action create) before you finish, so next time is faster.")
    return out


def _system_prompt(agent: Agent | None, dirs: list, mode: str, memory_block: str) -> str:
    who = f"You are {agent.name}" + (f", {agent.role}" if agent and agent.role else "") + "." if agent \
        else "You are a task agent."
    instructions = agent.system_prompt if agent and agent.system_prompt else ""
    dir_lines = "\n".join(f"- {d.path} ({d.access})" for d in dirs) or "- (none configured)"
    return f"""{who}
{instructions}

You complete objectives by calling tools, one at a time, inside Local AI Hub.
Every tool call is checked by a permission system (autonomy mode: {mode}); some need human approval.

Respond with ONLY one JSON object and nothing else, in one of these forms:
{{"thought": "<short reasoning>", "action": "tool", "tool": "<tool name>", "args": {{...}}}}
{{"thought": "<short reasoning>", "action": "finish", "answer": "<final report for the user>"}}

Available tools:
{_tool_catalog(agent)}

Approved directories (all file paths must be inside these):
{dir_lines}

Rules:
- Use only the tools listed above with exactly the documented arguments.
- Base your answer only on tool observations. Never claim an action happened unless an observation confirms it.
- If a tool call is denied or rejected, do not repeat it; adapt or finish and explain.
- Finish as soon as the objective is complete, or when it cannot be completed (explain why).
{_skills_block(agent)}
{("\n" + memory_block) if memory_block else ""}""".strip()


def _observation(step: TaskStep) -> str:
    payload: dict[str, Any] = {"status": step.status}
    if step.error:
        payload["error"] = step.error
    if step.result:
        payload["result"] = step.result
    text = json.dumps(payload, default=str)
    if len(text) > OBSERVATION_CHARS:
        text = text[:OBSERVATION_CHARS] + "...[truncated]"
    return f"Observation for step {step.index} ({step.tool_name}): {text}"


def build_messages(task: Task, agent: Agent | None, steps: list[TaskStep], system: str) -> list[ChatMessage]:
    plan = "\n".join(f"{i + 1}. {p}" for i, p in enumerate(task.plan or []))
    msgs = [ChatMessage("system", system),
            ChatMessage("user", f"Objective: {task.objective}" + (f"\n\nPlan:\n{plan}" if plan else ""))]
    for s in steps:
        if s.kind != "tool":
            continue
        action = {"thought": s.thought or "", "action": "tool", "tool": s.tool_name, "args": s.tool_args}
        msgs.append(ChatMessage("assistant", json.dumps(action)))
        msgs.append(ChatMessage("user", _observation(s)))
    return msgs


# --------------------------------------------------------------------------- manager
class TaskManager:
    def __init__(self) -> None:
        self.running: dict[int, asyncio.Task] = {}

    # ---------------- public API
    def create(self, db: Session, *, objective: str, agent_id: int | None = None,
               provider_id: int | None = None, model: str | None = None,
               autonomy_mode: str | None = None, max_steps: int | None = None) -> Task:
        agent = db.get(Agent, agent_id) if agent_id else agents.select_agent(db, objective)
        if agent_id and agent is None:
            raise LookupError("agent not found")
        if agent is not None and not agent.enabled:
            raise ValueError(f"agent '{agent.name}' is disabled")
        mode = policy.effective_mode(db, agent, autonomy_mode)
        task = Task(objective=objective.strip(), agent_id=agent.id if agent else None,
                    provider_id=provider_id, model_name=model, autonomy_mode=mode,
                    max_steps=max_steps or (agent.max_steps if agent else None)
                    or int(get_setting("task_max_steps", db)))
        db.add(task)
        db.flush()
        audit("task", "created", f"task #{task.id}: {task.objective[:120]}",
              agent_id=task.agent_id, task_id=task.id,
              details={"agent": agent.name if agent else None, "selected_automatically": agent_id is None,
                       "autonomy_mode": mode}, db=db)
        return task

    def start(self, task_id: int) -> None:
        if task_id in self.running and not self.running[task_id].done():
            return
        t = asyncio.create_task(self._run(task_id), name=f"task-{task_id}")
        self.running[task_id] = t
        t.add_done_callback(lambda _: self.running.pop(task_id, None))

    async def cancel(self, task_id: int) -> Task:
        with session_scope() as db:
            task = db.get(Task, task_id)
            if task is None:
                raise LookupError("task not found")
            if task.status in TERMINAL:
                raise ValueError(f"task already {task.status}")
            task.cancel_requested = True
        handle = self.running.get(task_id)
        if handle and not handle.done():
            handle.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(handle), timeout=10)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):  # noqa: BLE001
                pass
        with session_scope() as db:  # not running in this process (e.g. interrupted): finalise here
            task = db.get(Task, task_id)
            if task.status not in TERMINAL:
                self._mark_cancelled(db, task)
            return task

    def resume(self, task_id: int) -> None:
        with session_scope() as db:
            task = db.get(Task, task_id)
            if task is None:
                raise LookupError("task not found")
            if task.status != "interrupted":
                raise ValueError(f"only interrupted tasks can be resumed (status: {task.status})")
            if not task.resumable:
                raise ValueError(f"task is not safely resumable: {task.error}")
            task.status = "pending"
            task.attempt += 1
            task.error = None
            audit("task", "resumed", f"task #{task.id} resumed (attempt {task.attempt})",
                  agent_id=task.agent_id, task_id=task.id, db=db)
        self.start(task_id)

    def recover_on_startup(self) -> list[int]:
        """Mark tasks orphaned by a shutdown as interrupted; decide if each can safely resume."""
        resumable = []
        with session_scope() as db:
            for task in db.scalars(select(Task).where(Task.status.in_(ACTIVE))):
                unsafe = None
                for s in task.steps:
                    if s.status == "running":
                        tool = tools.TOOLS.get(s.tool_name or "")
                        if tool is not None and tool.mutating:
                            s.status = "interrupted"
                            s.error = "interrupted during execution; side effects unknown"
                            unsafe = f"step {s.index} ({s.tool_name}) was interrupted mid-execution"
                        else:
                            s.status = "pending"  # read-only: safe to re-run
                task.status = "interrupted"
                task.resumable = unsafe is None
                task.error = unsafe or "application stopped while the task was active"
                audit("task", "interrupted", f"task #{task.id} interrupted by shutdown "
                      + ("(resumable)" if unsafe is None else "(NOT resumable: " + unsafe + ")"),
                      level="warning", agent_id=task.agent_id, task_id=task.id, db=db)
                if unsafe is None:
                    resumable.append(task.id)
        return resumable

    async def shutdown(self) -> None:
        handles = [h for h in self.running.values() if not h.done()]
        for h in handles:
            h.cancel()
        # Do not mark them cancelled: the cancellation is due to shutdown, not the user.
        await asyncio.gather(*handles, return_exceptions=True)

    # ---------------- internals
    def _mark_cancelled(self, db: Session, task: Task) -> None:
        task.status = "cancelled"
        task.finished_at = utcnow()
        task.resumable = False
        for s in task.steps:
            if s.status in ("pending", "running", "awaiting_approval"):
                s.status = "cancelled"
                s.finished_at = utcnow()
                _publish_step(s)
        approvals.expire_for_task(db, task.id, status="cancelled")
        agents.set_run_outcome(db, task.agent_id, "stopped")
        audit("task", "cancelled", f"task #{task.id} cancelled", level="warning",
              agent_id=task.agent_id, task_id=task.id, db=db)
        _publish_task(task)

    def _set_status(self, task_id: int, status: str, **fields: Any) -> None:
        with session_scope() as db:
            t = db.get(Task, task_id)
            t.status = status
            for k, v in fields.items():
                setattr(t, k, v)
            db.flush()
            _publish_task(t)

    def _check_cancel(self, task_id: int) -> None:
        with session_scope() as db:
            if db.get(Task, task_id).cancel_requested:
                raise asyncio.CancelledError()

    async def _run(self, task_id: int) -> None:
        shutting_down = False
        try:
            await asyncio.wait_for(self._execute(task_id),
                                   timeout=float(get_setting("task_timeout_seconds")))
        except asyncio.CancelledError:
            with session_scope() as db:
                task = db.get(Task, task_id)
                if task.cancel_requested:
                    self._mark_cancelled(db, task)
                else:
                    shutting_down = True  # process shutdown; recover_on_startup handles it
            if shutting_down:
                raise
        except asyncio.TimeoutError:
            self._fail(task_id, "task exceeded its time limit", resumable=False)
        except (NoModelAvailable, ProviderError) as exc:
            # Model runtime problems are transient: keep the task resumable.
            with session_scope() as db:
                task = db.get(Task, task_id)
                task.status = "interrupted"
                task.resumable = True
                task.error = f"model provider error: {exc}"
                audit("task", "interrupted", task.error, level="error", agent_id=task.agent_id,
                      task_id=task_id, db=db)
                agents.set_run_outcome(db, task.agent_id, "failed")
                _publish_task(task)
        except TaskFailed as exc:
            self._fail(task_id, str(exc), resumable=False)
        except Exception as exc:  # noqa: BLE001
            log.exception("task %s crashed", task_id)
            self._fail(task_id, f"internal error: {type(exc).__name__}: {exc}", resumable=False)

    def _fail(self, task_id: int, error: str, resumable: bool) -> None:
        with session_scope() as db:
            task = db.get(Task, task_id)
            task.status = "failed"
            task.error = error
            task.resumable = resumable
            task.finished_at = utcnow()
            agents.set_run_outcome(db, task.agent_id, "failed")
            audit("task", "failed", f"task #{task_id} failed: {error}", level="error",
                  agent_id=task.agent_id, task_id=task_id, db=db)
            _publish_task(task)

    async def _execute(self, task_id: int) -> None:
        with session_scope() as db:
            task = db.get(Task, task_id)
            agent = db.get(Agent, task.agent_id) if task.agent_id else None
            allow_cloud = bool(get_setting("cloud_models_in_tasks", db))
            try:
                route = router.resolve(db, provider_id=task.provider_id, model=task.model_name, agent=agent,
                                       allow_cloud=allow_cloud)
            except NoModelAvailable as exc:
                if not allow_cloud:
                    raise TaskFailed(f"{exc}. Tasks read your files, so cloud models are blocked unless "
                                     "'Allow cloud models in tasks' is enabled in Settings.") from exc
                raise
            if route.route_name:  # keep the orchestrator route so a resume re-resolves it
                task.provider_id, task.model_name = None, route.route_name
            else:
                task.provider_id, task.model_name = route.provider_id, route.model
            task.started_at = task.started_at or utcnow()
            mode = task.autonomy_mode
            dirs = policy.approved_dirs(db, agent)
            memory_block = ""
            if agent is None or agent.memory_enabled:
                prefs = memory.preferences(db, agent.id if agent else None)
                hits = memory.search(db, task.objective, agent_id=agent.id if agent else None,
                                     limit=5, touch=True)
                memory_block = memory.format_memory_block(prefs, hits)
            system = _system_prompt(agent, dirs, mode, memory_block)
            temperature = agent.temperature if agent else 0.2
            max_tokens = agent.max_tokens if agent else None
            agent_id = agent.id if agent else None
            has_plan = any(s.kind == "plan" for s in task.steps)
            objective = task.objective
            agent_tools = list(agent.tools) if agent else []
            audit("task", "started", f"task #{task_id} running on {route.provider_name}/{route.model}"
                  + (f" via route {route.route_name}" if route.route_name else "") + " "
                  f"(mode: {mode})", agent_id=agent_id, task_id=task_id, db=db)
        # Thinking off: tasks need fast, well-formed JSON actions.
        options = ChatOptions(temperature=temperature, max_tokens=max_tokens, json_mode=True, think=False)

        # ---------------- phase 1: planning (advisory, persisted)
        if not has_plan:
            self._set_status(task_id, "planning")
            plan = await self._plan(route, objective, agent_tools, options, agent_id, task_id)
            with session_scope() as db:
                task = db.get(Task, task_id)
                task.plan = plan
                s = TaskStep(task_id=task_id, index=0, kind="plan", status="succeeded",
                             description="Planned approach", result={"plan": plan},
                             started_at=utcnow(), finished_at=utcnow())
                db.add(s)
                db.flush()
                _publish_step(s)

        # ---------------- phase 2: governed execution loop
        self._set_status(task_id, "running")
        answer: str | None = None
        parse_failures = 0
        while True:
            self._check_cancel(task_id)
            with session_scope() as db:
                task = db.get(Task, task_id)
                agent = db.get(Agent, agent_id) if agent_id else None
                steps = list(task.steps)
                tool_steps = [s for s in steps if s.kind == "tool"]
                pending = next((s for s in tool_steps if s.status in ("pending", "awaiting_approval")), None)
                max_steps = task.max_steps
                messages = build_messages(task, agent, steps, system)
            if pending is not None:  # resume an unfinished step first
                await self._process_step(pending.id, task_id, agent_id, mode)
                continue
            if len(tool_steps) >= max_steps:
                raise TaskFailed(f"step budget exhausted ({max_steps} tool calls) without finishing")

            result = await router.chat(route, messages, options, agent_id=agent_id, task_id=task_id,
                                       purpose="task.next_action")
            try:
                action = parse_json_object(result.content)
                kind = action.get("action")
                if kind not in ("tool", "finish"):
                    raise ValueError("'action' must be 'tool' or 'finish'")
                if kind == "tool" and not isinstance(action.get("tool"), str):
                    raise ValueError("'tool' must be a tool name")
            except ValueError as exc:
                parse_failures += 1
                audit("task", "invalid_model_output", f"unparseable action ({exc})", level="warning",
                      agent_id=agent_id, task_id=task_id, details={"output": result.content[:2000]})
                if parse_failures > 2:
                    raise TaskFailed("model repeatedly produced invalid action JSON") from exc
                system += ("\n\nIMPORTANT: your previous reply was not a valid action. Reply with ONE "
                           "JSON object exactly as specified.")
                continue
            parse_failures = 0
            if kind == "finish":
                answer = str(action.get("answer") or "").strip() or "(the agent gave no answer)"
                with session_scope() as db:
                    s = TaskStep(task_id=task_id, index=len(steps), kind="finish", status="succeeded",
                                 description="Agent reported completion", thought=action.get("thought"),
                                 result={"answer": answer}, started_at=utcnow(), finished_at=utcnow())
                    db.add(s)
                    db.flush()
                    _publish_step(s)
                break
            with session_scope() as db:
                args = action.get("args") if isinstance(action.get("args"), dict) else {}
                s = TaskStep(task_id=task_id, index=len(steps), kind="tool", status="pending",
                             description=f"{action['tool']}", thought=str(action.get("thought") or "")[:2000],
                             tool_name=action["tool"], tool_args=args)
                db.add(s)
                db.flush()
                step_id = s.id
                _publish_step(s)
            await self._process_step(step_id, task_id, agent_id, mode)

        # ---------------- phase 3: independent verification + report
        self._set_status(task_id, "verifying")
        await self._verify_and_report(task_id, agent_id, answer)

    async def _plan(self, route, objective, agent_tools, options, agent_id, task_id) -> list[str]:
        catalog = "\n".join(tools.TOOLS[n].prompt_signature() for n in agent_tools if n in tools.TOOLS)
        msgs = [
            ChatMessage("system", "You are a planner. Break the objective into at most 6 short, concrete "
                        "steps using the available tools. Respond with ONLY a JSON object: "
                        '{"steps": ["step 1", "step 2"]}\n\nAvailable tools:\n' + (catalog or "(none)")),
            ChatMessage("user", f"Objective: {objective}"),
        ]
        res = await router.chat(route, msgs, options, agent_id=agent_id, task_id=task_id, purpose="task.plan")
        try:
            steps = parse_json_object(res.content).get("steps")
            if isinstance(steps, list):
                return [str(x)[:300] for x in steps][:6]
        except ValueError:
            pass
        audit("task", "plan_unparsed", "planner output was not valid JSON; continuing without a plan",
              level="warning", agent_id=agent_id, task_id=task_id, details={"output": res.content[:1000]})
        return []

    async def _process_step(self, step_id: int, task_id: int, agent_id: int | None, mode: str) -> None:
        """Validate -> authorise -> (approve) -> execute -> verify a single tool step."""
        with session_scope() as db:
            step = db.get(TaskStep, step_id)
            agent = db.get(Agent, agent_id) if agent_id else None
            ctx = tools.build_context(db, agent, task_id)
            prepared = tools.prepare(step.tool_name or "", step.tool_args, ctx)
            tool_def = db.get(ToolDefinition, step.tool_name) if step.tool_name else None
            decision = policy.decide(db, agent, tool_def, mode)
            approval_id = step.approval_id

        def finish_step(status: str, error: str | None = None, result: dict | None = None,
                        verification: dict | None = None) -> None:
            with session_scope() as db:
                s = db.get(TaskStep, step_id)
                s.status, s.error = status, error
                s.result = result or {}
                s.verification = verification or {}
                s.finished_at = utcnow()
                db.flush()
                _publish_step(s)

        if prepared.status == "invalid":
            finish_step("failed", prepared.error)
            return
        if decision.outcome == policy.DENY or prepared.status == "denied":
            reason = decision.reason if decision.outcome == policy.DENY else prepared.error
            tools.log_denied(step_name := (prepared.tool.name if prepared.tool else "?"),
                             prepared.args.model_dump() if prepared.args else {}, ctx, reason, step_id)
            finish_step("denied", f"denied by governance: {reason}")
            log.info("denied %s: %s", step_name, reason)
            return

        decided_by = "auto:" + decision.reason
        if decision.outcome == policy.APPROVAL:
            with session_scope() as db:
                s = db.get(TaskStep, step_id)
                if approval_id is None:
                    a = approvals.create(db, task_id=task_id, step_id=step_id, agent_id=agent_id,
                                         tool_name=prepared.tool.name, args=prepared.args.model_dump(),
                                         risk_level=prepared.tool.risk_level, reason=decision.reason)
                    s.approval_id = approval_id = a.id
                s.status = "awaiting_approval"
                db.flush()
                _publish_step(s)
            self._set_status(task_id, "awaiting_approval")
            outcome = await approvals.wait(approval_id, float(get_setting("approval_timeout_seconds")))
            self._set_status(task_id, "running")
            if outcome != "approved":
                finish_step("rejected", f"approval {outcome}: the user did not approve this action")
                return
            decided_by = f"approved:#{approval_id}"

        self._check_cancel(task_id)
        with session_scope() as db:
            s = db.get(TaskStep, step_id)
            s.status = "running"
            s.started_at = utcnow()
            db.flush()
            _publish_step(s)
        out = await tools.execute(prepared, ctx, decision=decided_by, step_id=step_id)
        status = {"succeeded": "succeeded", "denied": "denied"}.get(out.status, "failed")
        finish_step(status, out.error, out.result, out.verification)

    async def _verify_and_report(self, task_id: int, agent_id: int | None, answer: str | None) -> None:
        """Deterministic verification. Never trusts the model's own claim of success."""
        checks: list[dict[str, Any]] = []
        warnings: list[str] = []
        with session_scope() as db:
            task = db.get(Task, task_id)
            steps = [s for s in task.steps if s.kind == "tool"]
            ctx = tools.build_context(db, db.get(Agent, agent_id) if agent_id else None, task_id)

        checks.append({"name": "agent finished", "passed": answer is not None,
                       "detail": "the agent issued a finish action" if answer else "no finish action"})
        succeeded = [s for s in steps if s.status == "succeeded"]
        unverified = [s for s in succeeded if not (s.verification or {}).get("passed")]
        checks.append({"name": "tool post-conditions", "passed": not unverified,
                       "detail": f"{len(succeeded) - len(unverified)}/{len(succeeded)} successful tool "
                                 "calls passed their post-condition checks"})
        # Re-check side effects now, at the end of the task.
        mutation_failures = []
        for s in succeeded:
            tool = tools.TOOLS.get(s.tool_name or "")
            if tool and tool.mutating and s.tool_name != "run_command":
                try:
                    v = await tool.verify(tool.Args.model_validate(s.tool_args), s.result, ctx)
                    if not v.get("passed"):
                        mutation_failures.append(f"step {s.index}")
                except Exception as exc:  # noqa: BLE001
                    mutation_failures.append(f"step {s.index} ({exc})")
        n_mut = sum(1 for s in succeeded if (t := tools.TOOLS.get(s.tool_name or "")) and t.mutating
                    and s.tool_name != "run_command")
        checks.append({"name": "side effects still present", "passed": not mutation_failures,
                       "detail": (f"could not confirm: {', '.join(mutation_failures)}" if mutation_failures
                                  else f"{n_mut} change(s) re-verified" if n_mut
                                  else "no side-effecting actions to verify")})
        for s in steps:
            if s.status in ("failed", "denied", "rejected", "interrupted"):
                warnings.append(f"step {s.index} {s.tool_name} {s.status}: {s.error}")
        if steps and not succeeded:
            warnings.append("no tool call succeeded; the answer is not grounded in any tool result")
        passed = all(c["passed"] for c in checks)
        verification = {"passed": passed, "checks": checks, "warnings": warnings,
                        "tool_calls": len(steps), "tool_calls_succeeded": len(succeeded)}

        lines = [answer or "(no answer)", "", "---", "Execution record (verified by Local AI Hub):"]
        for s in steps:
            lines.append(f"- step {s.index}: {s.tool_name} → {s.status}"
                         + (f" ({s.error})" if s.error else ""))
        lines.append(f"Verification: {'PASSED' if passed else 'FAILED'}")
        for c in checks:
            lines.append(f"  [{'x' if c['passed'] else ' '}] {c['name']}: {c['detail']}")
        for w in warnings:
            lines.append(f"  ! {w}")
        report = "\n".join(lines)

        with session_scope() as db:
            task = db.get(Task, task_id)
            task.verification = verification
            task.report = report
            task.finished_at = utcnow()
            task.status = "completed" if passed else "failed"
            task.error = None if passed else "verification failed"
            task.resumable = False
            s = TaskStep(task_id=task_id, index=len(task.steps), kind="verify",
                         status="succeeded" if passed else "failed", description="Independent verification",
                         verification=verification, started_at=utcnow(), finished_at=utcnow())
            db.add(s)
            agents.set_run_outcome(db, agent_id, "completed" if passed else "failed")
            memory.add_memory(db, kind="task", title=f"Task #{task_id}: {task.objective[:120]}",
                              content=f"Objective: {task.objective}\nOutcome: {task.status}\n"
                                      f"Answer: {(answer or '')[:1500]}",
                              source="system", agent_id=agent_id, task_id=task_id)
            memory.add_memory(db, kind="execution", title=f"Execution log for task #{task_id}",
                              content="\n".join(lines[4:]), source="system", agent_id=agent_id,
                              task_id=task_id)
            audit("task", "completed" if passed else "verification_failed",
                  f"task #{task_id} {task.status}", level="info" if passed else "error",
                  agent_id=agent_id, task_id=task_id, details=verification, db=db)
            db.flush()
            _publish_step(s)
            _publish_task(task)


manager = TaskManager()
