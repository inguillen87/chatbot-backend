"""What the school office sees of each case, and what the family must not see."""
import unittest

from extensions import db
from models import PymeTicket, TicketComentario
from tests.test_education_routes import TestEducationRoutes as _Base


class EducationCaseDeskTest(unittest.TestCase):
    """Reuses the school of the route tests without running them again."""

    setUpClass = classmethod(_Base.setUpClass.__func__)
    setUp, tearDown = _Base.setUp, _Base.tearDown

    def _case(self, **extra):
        response = self.client.post("/api/v1/education/cases", headers=self.auth_header, json={
            "school_id": self.school.id, "campus_id": self.campus.id, "section_id": self.section.id,
            "student_id": self.student.id, "guardian_id": self.guardian.id, "case_type": "convivencia",
            "asunto": "Algo que pasó en el recreo", "pregunta": "Quiero hablar por algo que pasó ayer.",
            "sensitivity_level": "sensitive", "channel": "whatsapp", **extra})
        self.assertEqual(response.status_code, 201, response.get_json())
        return response.get_json()

    def _listed(self):
        response = self.client.get("/api/v1/education/cases?envelope=1", headers=self.auth_header)
        self.assertEqual(response.status_code, 200)
        return response.get_json()["items"]

    def _say(self, case, text, *, team, origin="whatsapp"):
        db.session.add(TicketComentario(pyme_ticket_id=case["ticket_id"], comentario=text, es_admin=team, origen=origin))
        db.session.commit()

    def test_says_whose_turn_it_is_and_names_no_student(self):
        case = self._case()
        item = self._listed()[0]
        self.assertTrue(item["waiting_school_reply"])
        self.assertTrue(item["created_at"])
        self.assertIsNone(item["last_message_at"])
        self.assertIn(self.section.division, item["course_label"])
        self.assertEqual(item["guardian_name"], f"{self.guardian.first_name} {self.guardian.last_name}")
        self.assertIn("cerrado", item["ticket"]["next_states"])
        self.assertNotIn(self.student.last_name, str({k: v for k, v in item.items() if k != "guardian_name"}))

        self._say(case, "Lo estamos viendo.", team=True, origin="panel")
        self.assertFalse(self._listed()[0]["waiting_school_reply"])
        self._say(case, "¿Hay novedades?", team=False)
        item = self._listed()[0]
        self.assertTrue(item["waiting_school_reply"])
        self.assertTrue(item["last_message_at"])

    def test_a_note_of_the_system_is_not_an_answer(self):
        case = self._case()
        self._say(case, "Estado actualizado a 'en_proceso'", team=True, origin="sistema")
        self.assertTrue(self._listed()[0]["waiting_school_reply"])
        db.session.get(PymeTicket, case["ticket_id"]).estado = "cerrado"
        db.session.commit()
        item = self._listed()[0]
        self.assertFalse(item["waiting_school_reply"])
        self.assertEqual(item["ticket"]["next_states"], [])

    def test_the_family_never_reads_why_it_was_marked_or_who_took_it(self):
        case = self._case()
        base = f"/api/v1/education/cases/{case['school_case_id']}"
        taken = self.client.post(f"{base}/assign", headers=self.auth_header,
                                 json={"assignee_id": self.owner.id, "expected_assignee_id": None})
        self.assertEqual(taken.status_code, 200)
        self.assertEqual(taken.get_json()["assignee_name"], self.owner.name)
        marked = self.client.post(f"{base}/escalate", headers=self.auth_header,
                                  json={"sensitivity_level": "critical", "reason": "Motivo reservado"})
        self.assertEqual(marked.status_code, 200)
        self.assertIn("Motivo reservado", str(marked.get_json()["comments"]))
        self.assertTrue(marked.get_json()["waiting_school_reply"])

        ticket = db.session.get(PymeTicket, case["ticket_id"])
        seen = self.client.get(f"/tickets/chat/pyme/{ticket.id}/mensajes?pin={ticket.consulta_pin}")
        self.assertEqual(seen.status_code, 200, seen.get_json())
        self.assertNotIn("Motivo reservado", seen.get_data(as_text=True))
        self.assertNotIn("asignado a", seen.get_data(as_text=True))
