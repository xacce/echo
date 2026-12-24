"""A generator's slot choice must not become the next plan's default."""
import os
from unittest.mock import patch

from echo.testkit import TestCase, module


class PlanSlots(TestCase):
    tags = ("cpu-low", "disk-low")

    def test_scoped_tag_restores_the_callers_choice_even_after_a_failed_step(self):
        flow = module("matt-flow.flow")
        with patch.dict(os.environ, ECHO_SLOT_TAG="Shared"):
            with self.assertRaises(flow.FlowError):
                with flow.task_slots({"fields": {"matt_flow_slot_tag": "Batch"}}):
                    self.assertEqual("Batch", flow.slots.chosen_tag(None))
                    raise flow.FlowError("interrupted step")
            with flow.task_slots({"fields": {}}):
                self.assertEqual("Shared", flow.slots.chosen_tag(None))
            del os.environ["ECHO_SLOT_TAG"]
            with flow.task_slots({"fields": {}}):
                self.assertEqual("Work", flow.slots.chosen_tag(None))
            self.assertNotIn("ECHO_SLOT_TAG", os.environ)
