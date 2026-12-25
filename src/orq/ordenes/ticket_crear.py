"""ticket new, y la orden ticket de la que cuelgan las subórdenes de ticket_ver, ticket_ajustes y ticket_ciclo."""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

from ..config import MaestroSpec, Profile
from ..adapters.base import WEB_TOOLS
from ..core import models as M
from ..core.models import AssetSpec, ReviewReq, Scope, Ticket
from ..core.quota import QuotaBoard
from ..core.review import SAME_LAB_KINDS
from .comun import (
    NO_REVIEW_NOTE,
    REVIEWED_KINDS,
    _agent,
    _caller,
    _no_web,
    _profile,
    _stdin_text,
    _warn_signed_out,
    _web_line,
)
from .registro import Registro


def _agent_for_role(role) -> str:
    """The engine a project role asks for in its definition (``model: opus``), as motor:modelo@esfuerzo."""
    model = (role.model or "").strip().lower()
    if not model or model == "inherit":
        raise SystemExit(f"el rol {role.name} no dice qué modelo usa: añade --agent motor:modelo[@esfuerzo]")
    if ":" not in model:
        model = f"claude:{model}"
    return model + (f"@{role.effort}" if role.effort and "@" not in model else "")


def _engine_installed(engine: str) -> bool:
    from ..adapters import get_adapter

    try:
        return bool(get_adapter(engine).executable())
    except Exception:
        return False


def _cheaper_rung_line(ticket, profile: Profile) -> str | None:
    """The reminder for an S or M implement or validator asked with the most capable model of its laboratory's
    ladder, at any effort, away from the reserved and risky paths: the first rung of a cheaper model, what each
    costs per success when ``orq ranking`` knows both, and the command to change it. It only informs: nothing about
    the ticket changes."""
    from ..core import evaluacion, exploracion

    if ticket.kind not in exploracion.KINDS or ticket.difficulty not in exploracion.DIFFICULTIES or not ticket.author:
        return None
    asked = ticket.author.label()
    below = exploracion.below_top(profile.evaluacion.escalones, asked)
    if below is None or exploracion.forbidden_by(ticket, profile):
        return None
    below = MaestroSpec.parse(below).label()
    try:
        costs = evaluacion.cost_per_success(profile, ticket.kind, [asked, below])
    except Exception:       # a line of information never gets in the way of a ticket already created
        costs = None
    figures = f" Aquí, según orq ranking: {asked}, {costs[0]}; {below}, {costs[1]}." if costs else ""
    return (f"Coste: en un {ticket.difficulty} fuera de rutas reservadas o de riesgo se empieza por {below}, el primer "
            f"escalón de un modelo más barato que el de {asked}.{figures} Para cambiarlo antes de que empiece: "
            f"orq ticket reasignar {ticket.id} --agent {below}")


#: engines with a quota that no default ladder lists, tried after the ladders (Codex: OpenAI, the account's model)
FALLBACK_REVIEWERS = ("codex:codex@high",)


def _default_reviewer(profile: Profile, author_model: str, no_session: set[str] = frozenset(),
                      passed_over: set[str] | None = None, board: QuotaBoard | None = None,
                      spent: dict[str, float | None] | None = None) -> str | None:
    """The reviewer a ticket that writes code gets when nobody named one: walking each ladder
    (``[evaluacion] escalones``) from the dearest rung down, the first whose laboratory is not the author's (the
    same rule ``--review`` is checked with, core/review.lab_rule_violation), whose engine this computer has and
    whose model its catalogue knows; then the engines no ladder lists (FALLBACK_REVIEWERS). None when there is none.
    An engine in ``no_session`` is not chosen; the ones that would have been are added to ``passed_over``.
    With ``board``, nor is one it says cannot be launched now for quota: ``spent`` gets, for each such laboratory,
    the soonest it is back (None: not known)."""
    from ..core.reassign import has_margin
    from ..core.review import lab_rule_violation

    for ladder in [*profile.evaluacion.escalones, list(FALLBACK_REVIEWERS)]:
        for label in ladder:
            try:
                spec = MaestroSpec.parse(label)
            except ValueError:
                continue                    # a wrong entry in the profile: orq perfil says so elsewhere
            if spec is None or lab_rule_violation(author_model, spec.model):
                continue
            from ..core.catalog import model_problem

            if _engine_installed(spec.engine) and model_problem(spec.engine, spec.model) is None:
                if spec.engine in no_session:
                    if passed_over is not None:
                        passed_over.add(spec.engine)
                elif board is None or has_margin(board, profile, spec.engine, spec.model):
                    return label
                elif spent is not None:
                    back = board.blocked_until(spec.engine, spec.model, profile.stop_for(spec.engine))
                    if spent.get(spec.lab) is None or (back is not None and back < spent[spec.lab]):
                        spent[spec.lab] = back
    return None


def _check_paths(profile: Profile, args: argparse.Namespace) -> None:
    """``orq ticket new``: refuse a ``--context`` path, or the document of a ``spec_review``, that is nowhere, and a
    section or a range of lines (``ruta#sección``, ``ruta:10-20``) that its file does not have."""
    from ..core import worktrees
    from ..core.context import part_problem, path_exists, similar_path, split_part

    given = [("--context", split_part(profile.root, name, args.base)[0]) for name in args.context or []]
    if args.kind == "spec_review" and args.target:
        # a commit or a range is not a path
        is_ref = worktrees._git(profile.root, "rev-parse", "--verify", "--quiet", f"{args.target}^{{commit}}")[0] == 0
        if not is_ref:
            given.append(("--target", args.target))
    missing = []
    for option, name in given:
        if not path_exists(profile.root, name, args.base):
            close = similar_path(profile.root, name)
            missing.append(f"  {option} {name}" + (f"  (¿querías decir {close}?)" if close else ""))
    if missing:
        raise SystemExit("Ticket rechazado: estas rutas no existen (relativas a la raíz del proyecto, o completas):\n"
                         + "\n".join(missing))
    wrong = [f"  --context {name}: {problem}" for name in args.context or []
             if (problem := part_problem(profile, name, args.base))]
    if wrong:
        raise SystemExit("Ticket rechazado: estas partes no se pueden dar (ruta#sección, con el texto de un encabezado, "
                         "o ruta:inicio-fin):\n" + "\n".join(wrong))


def cmd_ticket_crear(args: argparse.Namespace) -> int:
    from ..core.labs import labs_signing
    from ..core.mailbox import Mailbox, MailboxError
    from ..core.review import audit_independence, commit_text, lab_rule_violation

    profile = _profile(args)
    box = Mailbox(profile.state_dir / "mailbox")
    from ..core import despues

    try:
        if args.action == "new":
            brief = args.brief or ""
            if args.brief_file == "-":
                brief = _stdin_text()
            elif args.brief_file:
                brief = Path(args.brief_file).read_text(encoding="utf-8")
            kind = args.kind
            if args.same_lab and kind not in SAME_LAB_KINDS:
                raise SystemExit(f"--mismo-laboratorio es solo para --kind audit_only o spec_review, y no para un "
                                 f"ticket {kind}: el --review de un implement o un spike sigue siendo de otro laboratorio")
            same_lab_by = ""
            if args.same_lab:
                same_lab_by = _caller(args)
                if same_lab_by not in ("humano", "maestro"):
                    raise SystemExit(f"--mismo-laboratorio lo piden solo la persona o el Maestro, no {same_lab_by}: una "
                                     f"auditoría que no es independiente es una decisión suya, no del agente de un ticket")
                if args.fixes:
                    raise SystemExit("--fixes no va con --mismo-laboratorio: una auditoría que no es independiente no "
                                     "corrige la cuenta de nadie en orq ranking")
            if args.web:
                if kind != "research":
                    raise SystemExit(f"--web es solo para --kind research, no para un ticket {kind}: una auditoría es ciega, "
                                     f"y a quien escribe se le añaden herramientas con agents.extra_tools en el perfil")
                if (asks := _caller(args)) not in ("humano", "maestro"):
                    raise SystemExit(f"--web lo ponen solo la persona o el Maestro, no {asks}: un lector con el código del "
                                     f"proyecto y red es una decisión suya, no del agente de un ticket")
            ticket = Ticket(
                id=args.id or box.next_id(args.prefix), kind=kind, title=args.title, brief=brief,
                state=M.DRAFT if args.draft else M.QUEUED, base=args.base, target=args.target,
                reviewed_model=args.reviewed_model, gates=args.gate or [], skip_gates=args.skip_gate or [],
                same_lab_audit=bool(args.same_lab), web=bool(args.web), context_files=args.context or [],
                acceptance_criteria=args.criteria or [], max_rounds=args.max_rounds,
                budget_usd=args.budget or 0.0, budget_tokens=args.budget_tokens or 0,
                validates=(args.validates or "").upper() or None,
                scope=Scope(branch=args.branch, allowed_write_globs=args.allow or [], forbidden_paths=args.forbid or []),
                created_by=args.by, difficulty=args.difficulty,
                created_by_model=(os.environ.get("ORQ_MODEL") or None) if os.environ.get("ORQ_MODE") == "maestro" else None,
            )
            for fixed in args.fixes or []:
                fixed = fixed.strip().upper()
                try:
                    earlier = box.get(fixed)
                except MailboxError:
                    raise SystemExit(f"--fixes {fixed}: ese ticket no existe")
                if earlier.state not in M.TERMINAL_STATES:
                    raise SystemExit(f"--fixes {fixed}: sigue abierto ({earlier.state_label()}); corrígelo con "
                                     f"orq ticket note o requeue, no con otro ticket")
                if fixed not in ticket.fixes:
                    ticket.fixes.append(fixed)
            _check_paths(profile, args)
            ticket.after = despues.validate(box, ticket.id, args.despues_de or [])
            if ticket.after and ticket.base and kind in ("implement", "spike", "validator"):
                print(f"Aviso: con --base {ticket.base} la rama nace de ahí, no de como quede la rama del proyecto cuando "
                      f"se resuelva lo que espera: quita --base para que traiga ese trabajo.", file=sys.stderr)
            ticket.locks =[n.strip().lower() for n in (args.lock or []) if n.strip()]
            if kind == "validator" and not ticket.validates:
                raise SystemExit("un validator escribe las pruebas de un ticket implement: di cuál con --for T-NNN")
            if kind == "research" and not args.readonly_ok:
                # a research ticket can ask for an HTML preview or PNGs it has no tool to make
                from ..core.context import needs_writer

                words = needs_writer("\n".join([args.title, brief, *(args.criteria or [])]))
                if words:
                    print(f"Error: un ticket research solo lee (no escribe archivos ni ejecuta comandos), y este pide: "
                          f"{', '.join(words)}. Si debe entregar archivos, capturas o ejecutar algo, créalo con "
                          f"--kind implement. Si de verdad es solo un informe, repite con --readonly-ok.", file=sys.stderr)
                    return 1
            if kind == "research" and not args.web and not args.readonly_ok:
                from ..core.context import needs_web

                words = needs_web("\n".join([args.title, brief, *(args.criteria or [])]))
                if words:
                    print(f"Aviso: este research parece pedir fuentes de internet ({', '.join(words[:5])}) y su agente no "
                          f"tiene acceso a la web. Si las necesita, créalo con --web (da red a un lector con el código del "
                          f"proyecto); si no, --readonly-ok calla este aviso.", file=sys.stderr)
            role_def = None
            if args.as_role:
                from ..core import kit as K
                role_def = K.scan(profile.root, user_level=False).role(args.as_role)
                if role_def is None:
                    raise SystemExit(f"no hay ningún rol «{args.as_role}» en el proyecto (orq adopt --dry-run los lista)")
                if not profile.kit.adopted:
                    print("Aviso: el proyecto no está adoptado (orq adopt); un motor que no sea Claude no recibirá el rol.",
                          file=sys.stderr)
                if not args.agent:
                    args.agent = _agent_for_role(role_def)
                refused = K.allow_outside_role(args.allow or [], role_def.writes_only)
                if refused:
                    # the role's own hook would refuse what the ticket asks it to write
                    raise SystemExit(f"Ticket rechazado: el rol «{args.as_role}» solo escribe en "
                                     f"{', '.join(role_def.writes_only)} (su hook lo impide), y --allow pide "
                                     f"{', '.join(refused)}. Usa otro rol o acota --allow.")
                if role_def.writes_only and not args.allow and kind == "implement":
                    print(f"Aviso: el rol «{args.as_role}» solo escribe en {', '.join(role_def.writes_only)}.",
                          file=sys.stderr)
            if kind == "asset":
                if not args.asset_type or not args.name:
                    raise SystemExit("un ticket asset necesita --asset-type (concept, texture o prop) y --name")
                prompt = args.prompt or brief
                if not prompt and not (args.asset_type == "prop" and args.image):
                    raise SystemExit("describe el recurso con --prompt (o --brief); un prop puede partir solo de --image")
                ticket.asset = AssetSpec(type=args.asset_type, name=args.name, prompt=prompt, negative=args.negative or "",
                                         image=args.image, variants=args.variants or (1 if args.asset_type == "prop" else 3),
                                         size=args.size or {"trim": 2048, "decal": 512}.get(args.asset_type, 1024),
                                         faces=args.faces or 4000, height_m=args.height, grade=args.grade, metal=args.metal,
                                         luminance=args.luminance, floor=args.floor, upscale=args.upscale,
                                         segmenter=args.segmenter or "pec", keep_highlights=args.keep_highlights,
                                         retries=args.retries if args.retries is not None else 1,
                                         rebake=not args.no_rebake, layout=args.layout, vertical=args.vertical,
                                         seed=args.seed or 7)
                for text in args.review or []:
                    review = _agent(text, args.role or "revisor de arte")
                    problem = lab_rule_violation(ticket.asset.generator, review.model)
                    if problem:
                        raise SystemExit("Ticket rechazado: " + problem)
                    ticket.reviews.append(ReviewReq(**review.model_dump()))
            elif not args.agent:
                raise SystemExit("falta --agent motor:modelo[@esfuerzo]: quién hace el ticket")
            elif kind in ("audit_only", "spec_review"):
                role = args.role or ("revisor" if kind == "spec_review" else "auditor")
                base = _agent(args.agent, role)
                ticket.reviews = [ReviewReq(**{**base.model_dump(), "mode": "spec_review" if kind == "spec_review" else "blind_audit"})]
                if kind == "spec_review" and not args.target:
                    raise SystemExit("spec_review necesita --target <ruta del documento>")
                # Without a declared author, whoever signed the commits stands in for it.
                spec = kind == "spec_review"
                signed = {} if args.reviewed_model else labs_signing(commit_text(
                    profile.root, None if spec else args.target, args.base, args.target if spec else None))
                problem, independence = audit_independence(ticket.same_lab_audit, args.reviewed_model, base.model, signed)
                if problem:
                    raise SystemExit("Ticket rechazado: " + problem)
                if ticket.same_lab_audit:
                    # said where everyone looks: its first history line, and to whoever created it. Who really ran the
                    # command (not --by), and whether another lab could have audited it then (the default reviewer's
                    # search): it is not refused for that, only said
                    from ..core.catalog import SIGN_IN, signed_out
                    from ..core.labs import UNKNOWN, lab_name, lab_of

                    known = args.reviewed_model if args.reviewed_model and lab_of(args.reviewed_model) != UNKNOWN else ""
                    passed_over: set[str] = set()
                    spent: dict[str, float | None] = {}
                    other = _default_reviewer(profile, known or base.model, signed_out(SIGN_IN), passed_over,
                                              QuotaBoard(), spent)
                    if other:
                        others = f"había otro laboratorio instalado y con sesión que podía auditar ({other})"
                    else:
                        lacking = [f"{lab_name(lab)} sin cuota, "
                                   + (f"vuelve el {time.strftime('%d/%m a las %H:%M', time.localtime(back))}"
                                      if back else "no se sabe cuándo vuelve") for lab, back in spent.items()]
                        lacking += [f"{', '.join(sorted(passed_over))} sin sesión"] if passed_over else []
                        others = ("no había otro laboratorio instalado"
                                  + (", con sesión y con cuota" if spent else " y con sesión")
                                  + " que pudiera auditar" + (f" ({'; '.join(lacking)})" if lacking else ""))
                    ticket.created_by = same_lab_by
                    ticket.history.append(M.HistoryItem(state=ticket.state, by=same_lab_by,
                                                        note=f"creado como auditoría {independence}; {others}"))
                    print(f"Auditoría {independence}; {others}. No cuenta como revisión de otro laboratorio ni como "
                          f"aprobación, y no puntúa en orq ranking: díselo a la persona.", file=sys.stderr)
                elif not independence.startswith("comprobada"):
                    print(f"Independencia entre laboratorios {independence}.", file=sys.stderr)
            else:
                ticket.author = _agent(args.agent, args.role or ("investigador" if kind == "research" else "autor"))
                if ticket.web:
                    if ticket.author.engine not in WEB_TOOLS:
                        raise SystemExit(f"Ticket rechazado: {_no_web(ticket.author.engine)}")
                    ticket.history.append(M.HistoryItem(state=ticket.state, by=_caller(args),
                                                        note="creado con acceso a la web de solo lectura (--web)"))
                for text in args.review or []:
                    review = _agent(text, "auditor")
                    problem = lab_rule_violation(ticket.author.model, review.model)
                    if problem:
                        raise SystemExit("Ticket rechazado: " + problem)
                    ticket.reviews.append(ReviewReq(**review.model_dump()))
            from ..core.catalog import SIGN_IN, signed_out

            no_session = signed_out(SIGN_IN)        # asked once: for the default reviewer and for the warning
            no_review = default_review = ""
            if args.sin_revision and (args.review or kind not in REVIEWED_KINDS):
                raise SystemExit("--sin-revision es para un implement o un spike sin --review"
                                 if args.review else f"--sin-revision no aplica a un ticket {kind}")
            if kind in REVIEWED_KINDS and ticket.author is not None and not ticket.reviews:
                # code nobody from another laboratory reads goes in unseen (T-012, T-013): a reviewer by default
                if args.sin_revision:
                    no_review = NO_REVIEW_NOTE
                else:
                    passed_over: set[str] = set()
                    chosen = _default_reviewer(profile, ticket.author.model, no_session, passed_over)
                    if chosen:
                        ticket.reviews.append(ReviewReq(**_agent(chosen, "auditor").model_dump()))
                        default_review = chosen
                    else:
                        lacking, why = "instalado", ""
                        if passed_over:
                            lacking = "con sesión"
                            why = " (" + "; ".join(f"{e} está sin sesión: {SIGN_IN[e]}" for e in sorted(passed_over)) + ")"
                        no_review = f"creado sin revisión: no hay ningún motor de otro laboratorio {lacking}{why}"
                        print(f"Aviso: no hay ningún motor de otro laboratorio {lacking} que revise lo que escriba "
                              f"{ticket.author.label()}{why}: el ticket se crea sin revisión.", file=sys.stderr)
                if no_review:
                    ticket.history.append(M.HistoryItem(state=ticket.state, by=args.by, note=no_review))
            if role_def is not None:
                # the role names who does the work: the author, or the single reviewer of an audit
                target = ticket.author or (ticket.reviews[0] if ticket.reviews else None)
                if target is not None:
                    target.native_agent = role_def.name
                    if not args.role:
                        target.role = role_def.name
            for req in ([ticket.author] if ticket.author else []) + list(ticket.reviews):
                if args.max_turns:
                    req.max_turns = args.max_turns
                if args.max_budget:
                    req.max_budget_usd = args.max_budget
                req.timeout_min = args.timeout_min or profile.limits.turn_timeout_min
            if kind != "asset":
                from ..core.evaluacion import prior_band

                ticket.prior = prior_band(ticket, list(profile.integrate.risky), root=profile.root)
            if ticket.kind in ("implement", "validator") and ticket.author is not None:
                from ..core import exploracion

                if not ticket.difficulty and _caller(args) == "maestro":
                    # the exploration (and the evaluation) need it before anyone works on the ticket
                    raise SystemExit("di lo difícil que crees que es con --difficulty S, M o L (antes de que nadie "
                                     "trabaje en él; orq lo compara con lo que mide al entregar)")
                if role_def is None:        # a project role fixes its own model: never explored
                    explored, _ = exploracion.decide(ticket, profile, box.list())
                    if explored and args.no_explorar:
                        ticket.explored = {"bucket": explored["bucket"], "from": explored["from"], "to": None,
                                           "would": explored["to"], "skipped": _caller(args)}
                    elif explored:
                        exploracion.apply(ticket, explored)
            if ticket.reviews and ticket.author is not None:
                from ..core.exploracion import decide_shadow

                ticket.shadow, _ = decide_shadow(ticket, profile)
            box.create(ticket)
            print(f"{ticket.id} creado ({ticket.state_label()}): {ticket.title}")
            if ticket.web:
                print(f"Este ticket lleva acceso a la web de solo lectura: {_web_line(ticket)}")
            if ticket.explored:
                from ..core.exploracion import why_line
                print(why_line(ticket.explored)[0].upper() + why_line(ticket.explored)[1:] + ".")
                if ticket.explored.get("to"):
                    print(f"Si este ticket no debe explorarse: orq ticket no-explorar {ticket.id} (o --no-explorar al crearlo)")
            elif not args.no_explorar:
                reminder = _cheaper_rung_line(ticket, profile)
                if reminder:
                    print(reminder)
            if default_review:
                print(f"Revisor por defecto: {default_review}, de otro laboratorio. Si este ticket no necesita "
                      f"revisión, créalo con --sin-revision.")
            elif no_review == NO_REVIEW_NOTE:
                print("Sin revisión, como pediste: lo que escriba no lo lee nadie de otro laboratorio.")
            if ticket.shadow:
                print(f"Revisor sombra: {ticket.shadow['reviewer']} revisa también, a ciegas y sin bloquear nada; solo "
                      f"sirve para medir revisores más baratos (orq ranking).")
            waits = [i for i, _ in despues.pending(profile, box, ticket)]
            if waits:
                print(f"{ticket.id} {despues.line(waits)}: no se prepara ni arranca hasta que esté resuelto "
                      f"(orq ticket despues {ticket.id}).")
            from ..core import solape

            for line in solape.warning(profile, box, ticket):
                print(line, file=sys.stderr)
            from ..core.context import weight_warning

            if heavy := weight_warning(ticket, profile):
                print(heavy, file=sys.stderr)
            if ticket.state == M.QUEUED:
                print("Lo lanza la interfaz de orq si está abierta; si no, ejecútalo con: orq run " + ticket.id)
            _warn_signed_out(ticket, no_session)
            return 0
    except MailboxError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 2


def _args_ticket(sub, common: argparse.ArgumentParser):
    t = sub.add_parser("ticket", parents=[common], help="crea y consulta tickets")
    tsub = t.add_subparsers(dest="action", required=True)
    return tsub


def _args_ticket_new(tsub, common: argparse.ArgumentParser) -> None:
    tn = tsub.add_parser("new", parents=[common])
    tn.add_argument("--kind", required=True, choices=["research", "audit_only", "spec_review", "implement", "spike", "asset",
                                                      "validator"])
    tn.add_argument("--for", dest="validates", metavar="T-NNN",
                    help="con --kind validator: el ticket implement cuyas pruebas escribe contra la especificación")
    tn.add_argument("--readonly-ok", action="store_true",
                    help="crea el research aunque su texto parezca pedir archivos, capturas o ejecutar algo, y "
                         "calla el aviso de que pide fuentes de internet sin --web")
    tn.add_argument("--web", action="store_true",
                    help="solo research: su agente también busca y abre páginas de internet, sin escribir ni ejecutar "
                         "nada (es un lector con el código del proyecto y red)")
    tn.add_argument("--title", required=True)
    tn.add_argument("--agent", help="quien ejecuta: motor:modelo[@esfuerzo] (un asset no lo lleva: lo genera ComfyUI)")
    tn.add_argument("--as", dest="as_role", help="un rol del proyecto (.claude/agents...): Claude lo ejecuta como su "
                                                  "subagente; otros motores reciben su definición. Sin --agent usa el modelo del rol")
    tn.add_argument("--lock", action="append", help="cerrojo que el ticket toma mientras trabaja (unity, adb, phone, main...); repetible")
    tn.add_argument("--asset-type", choices=["concept", "texture", "trim", "decal", "prop"], help="asset: qué se genera")
    tn.add_argument("--name", help="asset: nombre base según la nomenclatura del proyecto (SM_..., T_...)")
    tn.add_argument("--prompt", help="asset: descripción del recurso (si no, se usa --brief)")
    tn.add_argument("--negative", help="asset (texture): lo que no debe aparecer")
    tn.add_argument("--image", help="asset (prop): imagen de partida, o ticket:T-001 para el concepto que eligió su revisor")
    tn.add_argument("--variants", type=int, help="asset: cuántas variantes (3 por defecto; prop, 1)")
    tn.add_argument("--size", type=int, help="asset: tamaño de textura en píxeles (1024 por defecto)")
    tn.add_argument("--faces", type=int, help="asset (prop): triángulos como máximo (4000 por defecto)")
    tn.add_argument("--height", type=float, help="asset (prop): alto en metros")
    tn.add_argument("--grade", choices=["frio", "apagado"], help="asset: corrección de color")
    tn.add_argument("--metal", action="store_true", help="asset (prop): conservar el metálico que estima el modelo 3D")
    tn.add_argument("--seed", type=int, help="asset: semilla")
    tn.add_argument("--luminance", type=float,
                    help="asset: albedo lineal medio del color (no la luminancia en pantalla). Textura y franja: se "
                         "ajusta a este valor (un muro detrás de los personajes, ~0.30). Prop: mínimo, solo aclara (~0.16)")
    tn.add_argument("--floor", type=float, help="asset: albedo lineal mínimo (juntas y grietas de una textura, 0.06; lo más oscuro de un prop, 0.05)")
    tn.add_argument("--upscale", action="store_true", help="asset (texture, trim): entrega también al doble de tamaño")
    tn.add_argument("--segmenter", choices=["pec", "adaptive"], help="asset (prop): corte de UV; adaptive da menos islas")
    tn.add_argument("--keep-highlights", action="store_true", help="asset (prop): no recortar los brillos del color")
    tn.add_argument("--layout", choices=["ashlar", "ashlar-alt", "slab", "plinth", "plaster"],
                    help="asset (texture): aparejo por regla (hiladas, juntas claras) con la superficie de piedra que pinta SDXL")
    tn.add_argument("--vertical", action="store_true", help="asset (decal): mancha que cae en vertical (churretes)")
    tn.add_argument("--no-rebake", action="store_true",
                    help="asset (prop): deja la malla y las UV tal como salen del generador (sin rehornear en Blender)")
    tn.add_argument("--retries", type=int, help="asset: cuántas veces regenerar con otra semilla si el revisor lo rechaza (1)")
    tn.add_argument("--review", action="append",
                    help="revisor de otro laboratorio; repetible. Un implement o spike sin --review lleva uno por "
                         "defecto: el primer escalón de otro laboratorio instalado ([evaluacion] escalones)")
    tn.add_argument("--sin-revision", action="store_true",
                    help="implement o spike sin revisor (queda escrito en el ticket y se ve como «sin revisión»)")
    tn.add_argument("--difficulty", choices=["S", "M", "L"], type=str.upper,
                    help="lo difícil que crees que es, antes de que nadie trabaje: S, M o L. orq lo guarda aparte de lo "
                         "que mide y compara las dos cosas (orq ranking)")
    tn.add_argument("--no-explorar", action="store_true",
                    help="este ticket lo hace el agente que dices aunque le toque exploración (orq ranking); queda contado")
    tn.add_argument("--fixes", action="append", metavar="T-NNN",
                    help="ticket cerrado cuyo trabajo entregado corrige este; repetible")
    tn.add_argument("--despues-de", action="append", metavar="T-NNN",
                    help="queda en cola sin prepararse ni arrancar hasta que ese esté resuelto: un implement o spike, "
                         "integrado; los demás, cerrado como hecho. Repetible")
    tn.add_argument("--brief")
    tn.add_argument("--brief-file")
    tn.add_argument("--role")
    tn.add_argument("--target", help="commit, rango o ruta a revisar")
    tn.add_argument("--base", help="commit de partida o de comparación")
    tn.add_argument("--reviewed-model", help="modelo que escribió lo que se revisa")
    tn.add_argument("--mismo-laboratorio", dest="same_lab", action="store_true",
                    help="audit_only o spec_review: el auditor puede ser del laboratorio del autor (cuando no queda "
                         "otro). Queda marcada siempre como NO independiente: no cuenta como aprobación ni puntúa")
    tn.add_argument("--criteria", action="append")
    tn.add_argument("--context", action="append")
    tn.add_argument("--gate", action="append")
    tn.add_argument("--skip-gate", action="append",
                    help="no pasa esta compuerta por defecto (un validador que aún no compila a propósito)")
    tn.add_argument("--allow", action="append", help="glob de archivos que se pueden modificar")
    tn.add_argument("--forbid", action="append", help="glob de archivos que no se pueden tocar")
    tn.add_argument("--branch")
    tn.add_argument("--max-rounds", type=int, default=2)
    tn.add_argument("--max-turns", type=int)
    tn.add_argument("--max-budget", type=float, help="tope de UNA ejecución de Claude, en dólares")
    tn.add_argument("--budget", type=float, help="lo que puede gastar el ticket entero, en dólares, antes de pararse")
    tn.add_argument("--budget-tokens", type=int, help="lo mismo en tokens (para los motores que no dan coste, como agy)")
    tn.add_argument("--timeout-min", type=float,
                    help="minutos que puede durar cada turno de su autor y de sus revisores (sin esto, [limits] "
                         "turn_timeout_min del perfil: 120)")
    tn.add_argument("--id")
    tn.add_argument("--prefix", default="T")
    tn.add_argument("--draft", action="store_true", help="no lo pone en cola todavía")
    tn.add_argument("--by", default="maestro")
    tn.set_defaults(func=cmd_ticket_crear)


def registrar(registro: Registro) -> None:
    registro.orden(130, _args_ticket, grupo="ticket")
    registro.orden(10, _args_ticket_new, en="ticket")
