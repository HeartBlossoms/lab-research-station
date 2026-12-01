"""实验室科研服务站 — Flask 应用入口（无需登录）。"""
from __future__ import annotations

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, url_for
from itsdangerous import BadSignature, URLSafeSerializer

import config
import history_log
import magnet_logic as magnet
import schedule_logic as logic
from db import db_session, ensure_db, utc_now


EXPERIMENT_STEPS = {
    "spin-coating": {
        "title": "制备 CZTS 前驱体薄膜",
        "template": "experiments/spin_coating.html",
    },
    "selenization": {
        "title": "制备 CZTSSe 吸收层",
        "template": "experiments/selenization.html",
    },
    "cds": {"title": "制备 CdS 缓冲层", "template": "experiments/cds.html"},
    "window-layer": {
        "title": "制备 i-ZnO/ITO 窗口层",
        "template": "experiments/window_layer.html",
    },
}


def _check_admin_password(raw: str | None) -> bool:
    return (raw or "") == config.ADMIN_PASSWORD


def _duty_mode() -> str:
    raw = (request.args.get("duty") or request.form.get("duty") or "").strip().lower()
    if raw in ("glass", "magnet"):
        return raw
    return "glass"


def create_app() -> Flask:
    ensure_db()
    with db_session(immediate=True) as conn:
        logic.ensure_schedule_ready(conn)
        magnet.ensure_magnet_ready(conn)

    app = Flask(__name__)
    app.secret_key = config.SECRET_KEY
    glass_swap_confirmation = URLSafeSerializer(app.secret_key, salt="glass-swap-confirmation")

    @app.route("/login", methods=["GET", "POST"])
    @app.route("/logout", methods=["GET", "POST"])
    def legacy_auth_gone():
        return redirect(url_for("duty_page"))

    @app.get("/")
    def index():
        if request.args.get("duty", "").strip().lower() in ("glass", "magnet"):
            return redirect(url_for("duty_page", duty=_duty_mode()))
        return render_template("index.html")

    @app.get("/duty")
    def duty_page():
        with db_session() as conn:
            history_log.ensure_history_tables(conn)
            current = logic.get_current_pending_shift(conn)
            adjacent = logic.get_adjacent_shifts(conn, current)
            board = []
            glass_round_total = config.SHIFTS_PER_ROUND
            if current:
                board = logic.round_progress_board(conn, current["round_id"])
                glass_round_total = len(logic.get_shifts_for_round(conn, current["round_id"]))
            else:
                last_round = conn.execute(
                    """
                    SELECT * FROM rounds
                    WHERE status IN ('published', 'completed')
                    ORDER BY round_number DESC
                    LIMIT 1
                    """
                ).fetchone()
                if last_round:
                    board = logic.round_progress_board(conn, last_round["id"])
                    glass_round_total = len(logic.get_shifts_for_round(conn, last_round["id"]))
            stats = logic.completion_stats(conn)
            undoable = history_log.latest_undoable(conn)
            magnet_current = magnet.get_current_magnet_shift(conn)
            magnet_adj = magnet.get_adjacent_magnet(conn, magnet_current)
            magnet_shifts = magnet.list_magnet_shifts(conn)
            magnet_board = magnet.magnet_progress_board(conn)
            magnet_stats = magnet.magnet_completion_stats(conn)
            magnet_undoable = magnet.latest_magnet_undoable(conn)
        return render_template(
            "duty.html",
            current=current,
            previous=adjacent.get("previous"),
            next_shift=adjacent.get("next"),
            waiting_next_round=adjacent.get("waiting_next_round"),
            board=board,
            stats=stats,
            planned_rounds=config.TOTAL_ROUNDS,
            glass_round_total=glass_round_total,
            can_undo=undoable is not None,
            undo_hint=undoable["summary"] if undoable else "",
            magnet_current=magnet_current,
            magnet_previous=magnet_adj.get("previous"),
            magnet_next=magnet_adj.get("next"),
            magnet_waiting_all_done=magnet_adj.get("waiting_all_done"),
            magnet_shifts=magnet_shifts,
            magnet_total=len(magnet_shifts),
            magnet_board=magnet_board,
            magnet_stats=magnet_stats,
            magnet_can_undo=magnet_undoable is not None,
            magnet_undo_hint=magnet_undoable["summary"] if magnet_undoable else "",
            duty=_duty_mode(),
        )

    @app.route("/schedule")
    @app.get("/duty/schedule")
    def schedule_page():
        with db_session() as conn:
            current = logic.get_current_pending_shift(conn)
            glass_round = None
            glass_shifts: list = []
            if current:
                glass_round = {
                    "id": current["round_id"],
                    "round_number": current["round_number"],
                    "status": "published",
                }
                glass_shifts = [dict(s) for s in logic.get_shifts_for_round(conn, current["round_id"])]
            else:
                last_round = conn.execute(
                    """
                    SELECT * FROM rounds
                    ORDER BY round_number DESC
                    LIMIT 1
                    """
                ).fetchone()
                if last_round:
                    glass_round = dict(last_round)
                    glass_shifts = [
                        dict(s) for s in logic.get_shifts_for_round(conn, last_round["id"])
                    ]
            glass_board = (
                logic.round_progress_board(conn, glass_round["id"]) if glass_round else []
            )
            stats = logic.completion_stats(conn)
            magnet_shifts = magnet.list_magnet_shifts(conn)
            magnet_current = magnet.get_current_magnet_shift(conn)
            magnet_board = magnet.magnet_progress_board(conn)
        return render_template(
            "schedule.html",
            glass_round=glass_round,
            glass_shifts=glass_shifts,
            glass_board=glass_board,
            stats=stats,
            current=current,
            magnet_shifts=magnet_shifts,
            magnet_current=magnet_current,
            magnet_board=magnet_board,
            duty=_duty_mode(),
        )

    @app.route("/history")
    @app.get("/duty/history")
    def history_page():
        with db_session() as conn:
            payload = logic.history_payload(conn)
            payload.update(magnet.magnet_history_payload(conn))
        return render_template("history.html", duty=_duty_mode(), **payload)

    @app.get("/experiments")
    @app.get("/experiments/<step_id>")
    def experiments_page(step_id: str | None = None):
        if step_id is not None and step_id not in EXPERIMENT_STEPS:
            abort(404)
        return render_template(
            "experiments/index.html", steps=EXPERIMENT_STEPS, open_step=step_id
        )

    @app.route("/preferences", methods=["GET", "POST"])
    @app.route("/duty/preferences", methods=["GET", "POST"])
    def preferences_page():
        with db_session(immediate=True) as conn:
            members = [dict(m) for m in logic.ordered_members(conn)]
            selected_id = request.values.get("member_id") or request.form.get("member_id")
            selected_id_int = int(selected_id) if selected_id and str(selected_id).isdigit() else None

            if request.method == "POST" and selected_id_int:
                prefer_any = request.form.get("prefer_any") == "1"
                p1 = request.form.get("partner1") or ""
                p2 = request.form.get("partner2") or ""
                partner1_id = int(p1) if p1.isdigit() else None
                partner2_id = int(p2) if p2.isdigit() else None
                if prefer_any:
                    partner1_id = partner2_id = None
                else:
                    ids = [x for x in [partner1_id, partner2_id] if x]
                    if not ids:
                        flash("请选择 1–2 名希望合作的搭档，或勾选「都可以」", "error")
                        return redirect(
                            url_for(
                                "preferences_page",
                                member_id=selected_id_int,
                                duty=_duty_mode(),
                            )
                        )
                    if partner1_id == partner2_id:
                        partner2_id = None
                conn.execute(
                    """
                    INSERT INTO preferences
                        (member_id, prefer_any, partner1_id, partner2_id, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(member_id) DO UPDATE SET
                        prefer_any = excluded.prefer_any,
                        partner1_id = excluded.partner1_id,
                        partner2_id = excluded.partner2_id,
                        updated_at = excluded.updated_at
                    """,
                    (
                        selected_id_int,
                        1 if prefer_any else 0,
                        partner1_id,
                        partner2_id,
                        utc_now(),
                    ),
                )
                flash("搭档偏好已保存（后续重新排班时优先考虑）", "ok")
                return redirect(
                    url_for(
                        "preferences_page",
                        member_id=selected_id_int,
                        duty=_duty_mode(),
                    )
                )

            pref = None
            others = members
            if selected_id_int:
                pref = conn.execute(
                    "SELECT * FROM preferences WHERE member_id = ?",
                    (selected_id_int,),
                ).fetchone()
                others = [m for m in members if m["id"] != selected_id_int]
        return render_template(
            "preferences.html",
            members=members,
            others=others,
            selected_id=selected_id_int,
            pref=dict(pref) if pref else None,
            duty=_duty_mode(),
        )

    @app.route("/swap", methods=["GET", "POST"])
    @app.route("/duty/swap", methods=["GET", "POST"])
    def swap_page():
        error = None
        confirmation = None
        overlap_details = []
        leave_id = enter_id = None
        duty = _duty_mode()
        if request.method == "POST":
            posted = (request.form.get("duty") or "").strip().lower()
            if posted in ("glass", "magnet"):
                duty = posted
        with db_session(immediate=True) as conn:
            if duty == "magnet":
                form_opts = magnet.magnet_swap_form_options(conn)
                current = form_opts["current"]
                recent = magnet.recent_magnet_swaps(conn, limit=10)
                if request.method == "POST" and current:
                    try:
                        leave_id = int(request.form.get("leave_member_id") or 0)
                        enter_id = int(request.form.get("enter_member_id") or 0)
                        expected_shift_id = int(request.form["magnet_shift_id"]) if "magnet_shift_id" in request.form else None
                    except ValueError:
                        error = "请选择有效的人员"
                    else:
                        result = magnet.apply_magnet_person_swap(
                            conn, leave_id, enter_id, expected_shift_id=expected_shift_id
                        )
                        if result.get("ok"):
                            flash(result["message"], "ok")
                            return redirect(url_for("swap_page", duty="magnet"))
                        error = result.get("error") or "调班失败"
                round_number = None
                magnet_total = len(magnet.list_magnet_shifts(conn))
            else:
                magnet_total = 0
                form_opts = logic.swap_form_options(conn)
                current = form_opts["current"]
                recent = [
                    dict(x)
                    for x in conn.execute(
                        """
                        SELECT sr.*, r.round_number
                        FROM swap_records sr
                        JOIN rounds r ON r.id = sr.round_id
                        ORDER BY sr.id DESC
                        LIMIT 10
                        """
                    ).fetchall()
                ]
                if request.method == "POST" and current:
                    try:
                        token = request.form.get("confirm_glass_swap")
                        if token:
                            leave_id, enter_id, expected_shift_id, confirmed_plan = (
                                glass_swap_confirmation.loads(token)
                            )
                        else:
                            leave_id = int(request.form.get("leave_member_id") or 0)
                            enter_id = int(request.form.get("enter_member_id") or 0)
                            expected_shift_id = int(request.form.get("glass_shift_id") or current["id"])
                            confirmed_plan = None
                    except BadSignature:
                        error = "这次调班确认已失效，请重新选择人员"
                    except (TypeError, ValueError):
                        error = "请选择有效的人员"
                    else:
                        if expected_shift_id != current["id"]:
                            error = "当前班次已更新，请重新选择人员并确认调班"
                        else:
                            result = logic.apply_person_swap(
                                conn, leave_id, enter_id, confirmed_plan=confirmed_plan
                            )
                            if result.get("ok"):
                                flash(result["message"], "ok")
                                return redirect(url_for("swap_page", duty="glass"))
                            if result.get("confirm_plan"):
                                confirmation = glass_swap_confirmation.dumps(
                                    (leave_id, enter_id, expected_shift_id, result["confirm_plan"])
                                )
                                overlap_details = result["overlap_details"]
                            else:
                                error = result.get("error") or "调班失败"
                round_number = current["round_number"] if current else None
        return render_template(
            "swap.html",
            current=current,
            leave_options=form_opts["leave_options"],
            enter_options=form_opts["enter_options"],
            recent=recent,
            error=error,
            confirmation=confirmation,
            overlap_details=overlap_details,
            selected_leave=leave_id,
            selected_enter=enter_id,
            round_number=round_number,
            magnet_total=magnet_total,
            duty=duty,
        )

    @app.route("/admin", methods=["GET", "POST"])
    @app.route("/duty/admin", methods=["GET", "POST"])
    def admin_page():
        with db_session(immediate=True) as conn:
            members = [dict(m) for m in logic.ordered_members(conn)]
            round_count = conn.execute("SELECT COUNT(*) AS c FROM rounds").fetchone()["c"]
            if request.method == "POST":
                action = request.form.get("action")
                if action == "update_names":
                    for m in members:
                        mid = m["id"]
                        name = (request.form.get(f"name_{mid}") or "").strip()
                        if not name:
                            flash("姓名不能为空", "error")
                            return redirect(url_for("admin_page", duty=_duty_mode()))
                        conn.execute(
                            "UPDATE members SET name = ? WHERE id = ?",
                            (name, mid),
                        )
                    flash("姓名已更新", "ok")
                    return redirect(url_for("admin_page", duty=_duty_mode()))
                if action == "reset_schedule":
                    if not _check_admin_password(request.form.get("admin_password")):
                        flash("管理员密码错误", "error")
                        return redirect(url_for("admin_page", duty=_duty_mode()))
                    result = history_log.reset_to_default(conn)
                    if result.get("ok"):
                        flash(result.get("message") or "已恢复默认排班表（已洗记录保留）", "ok")
                    else:
                        flash(result.get("error") or "恢复失败", "error")
                    return redirect(url_for("admin_page", duty=_duty_mode()))

        return render_template(
            "admin.html",
            members=members,
            round_count=round_count,
            planned_rounds=config.TOTAL_ROUNDS,
            duty=_duty_mode(),
        )

    @app.post("/api/complete")
    def api_complete():
        payload = request.get_json(silent=True) or {}
        shift_id = payload.get("shift_id") or request.form.get("shift_id")
        actor_id = payload.get("actor_id") or request.form.get("actor_id")
        try:
            shift_id_int = int(shift_id) if shift_id not in (None, "") else None
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "班次无效"}), 400
        try:
            actor_id_int = int(actor_id) if actor_id not in (None, "") else None
        except (TypeError, ValueError):
            actor_id_int = None
        with db_session(immediate=True) as conn:
            result = logic.complete_current_shift(conn, actor_id_int, shift_id_int)
        status = 200 if result.get("ok") else 400
        return jsonify(result), status

    @app.post("/api/magnet/complete")
    def api_magnet_complete():
        payload = request.get_json(silent=True) or {}
        shift_id = payload.get("shift_id") or request.form.get("shift_id")
        try:
            shift_id_int = int(shift_id) if shift_id not in (None, "") else None
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "班次无效"}), 400
        with db_session(immediate=True) as conn:
            result = magnet.complete_magnet_shift(conn, shift_id_int)
        status = 200 if result.get("ok") else 400
        return jsonify(result), status

    @app.post("/api/magnet/undo")
    def api_magnet_undo():
        payload = request.get_json(silent=True) or {}
        password = payload.get("admin_password") or request.form.get("admin_password")
        if not _check_admin_password(password):
            return jsonify({"ok": False, "error": "管理员密码错误"}), 403
        with db_session(immediate=True) as conn:
            result = magnet.undo_magnet_last(conn)
        status = 200 if result.get("ok") else 400
        return jsonify(result), status

    @app.post("/api/undo")
    def api_undo():
        payload = request.get_json(silent=True) or {}
        password = payload.get("admin_password") or request.form.get("admin_password")
        if not _check_admin_password(password):
            return jsonify({"ok": False, "error": "管理员密码错误"}), 403
        with db_session(immediate=True) as conn:
            result = history_log.undo_last(conn)
        status = 200 if result.get("ok") else 400
        return jsonify(result), status

    @app.get("/api/state")
    def api_state():
        with db_session() as conn:
            current = logic.get_current_pending_shift(conn)
            adjacent = logic.get_adjacent_shifts(conn, current)
            undoable = history_log.latest_undoable(conn)
        return jsonify(
            {
                "ok": True,
                "current": current,
                "previous": adjacent.get("previous"),
                "next": adjacent.get("next"),
                "waiting_next_round": adjacent.get("waiting_next_round"),
                "can_undo": undoable is not None,
            }
        )

    @app.context_processor
    def inject_globals():
        return {"app_title": "实验室科研服务站", "duty": _duty_mode()}

    return app


app = create_app()


if __name__ == "__main__":
    print(f"实验室轮班 启动于 http://{config.HOST}:{config.PORT}")
    print("洗玻璃 / 洗磁子 · 无需登录")
    app.run(host=config.HOST, port=config.PORT, debug=False, threaded=True)
