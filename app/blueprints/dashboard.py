"""Dashboard route: the authenticated index page (P3.1: ten real panels)."""
from ..app import index, track_health, track_tab
from ..views.dashboard import (
    academics,
    attendance,
    campus,
    faculty,
    fees,
    helper,
    marks,
    settings,
    timetable,
)
from . import FlatBlueprint

bp = FlatBlueprint("dashboard", __name__)

bp.add_url_rule("/", view_func=index)
bp.add_url_rule("/attendance", view_func=attendance)
bp.add_url_rule("/timetable", view_func=timetable)
bp.add_url_rule("/marks", view_func=marks)
bp.add_url_rule("/campus", view_func=campus)
bp.add_url_rule("/academics", view_func=academics)
bp.add_url_rule("/fees", view_func=fees)
bp.add_url_rule("/helper", view_func=helper)
bp.add_url_rule("/faculty", view_func=faculty)
bp.add_url_rule("/settings", view_func=settings)
bp.add_url_rule("/api/track/tab", methods=["POST"], view_func=track_tab)
bp.add_url_rule("/api/health/sample", methods=["POST"], view_func=track_health)
