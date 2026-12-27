"""Synthetic Gadget envelopes only. No authentication material, network or device setup."""
import unittest
from v13_origin import ReviewOrigin, _receipt


def ack():
    return dict(message_id="wake",session_id="lab-a",is_thread=True)


def event(task="task",parent="wake",status="running",session="lab-a"):
    fields=dict(session_id=session,task_id=task,status=status)
    if parent is not None:
        fields["reply_to_message_id"]=parent
    return dict(type="event",event="task.status",payload=fields)


def request(**fields):
    return dict(dict(command="alpha.review",method="link.invoke",params={},id="call"),**fields)


class OriginTests(unittest.TestCase):
    def setUp(self):
        self.o=ReviewOrigin("lab-a")
        self.f=request(session_id="lab-a",task_id="task")

    def arm(self):
        self.o.acknowledge(ack())
        self.o.event(event())

    def test_in_order(self):
        self.arm()
        self.assertTrue(self.o.check(self.f))

    def test_status_before_ack(self):
        self.o.event(event())
        self.o.acknowledge(ack())
        self.assertTrue(self.o.check(self.f))

    def test_decoy_in_params(self):
        self.arm()
        self.assertFalse(self.o.check(request(params=dict(session_id="lab-a",task_id="task"))))

    def test_missing_task_link(self):
        self.o.acknowledge(ack())
        self.o.event(event(parent=None))
        self.assertFalse(self.o.check(self.f))

    def test_no_other_session(self):
        self.o.acknowledge(ack())
        self.o.event(event(session="other"))
        self.assertFalse(self.o.check(self.f))

    def test_bad_parent(self):
        self.o.acknowledge(ack())
        self.o.event(event(parent="wrong"))
        self.assertFalse(self.o.check(self.f))

    def test_incomplete_frame(self):
        self.arm()
        self.assertFalse(self.o.check(request(task_id="task")))
        self.assertFalse(self.o.check(request(id="two",session_id="lab-a")))

    def test_no_ack(self):
        self.o.event(event())
        self.assertRaises(ValueError,self.o.check,self.f)

    def test_old_invocation(self):
        self.arm()
        self.assertTrue(self.o.check(self.f))
        self.assertRaises(ValueError,self.o.check,self.f)

    def test_end(self):
        self.arm()
        self.o.event(event(status="completed"))
        self.assertRaises(ValueError,self.o.check,self.f)

    def test_ambiguous_task(self):
        self.arm()
        self.assertRaises(ValueError,self.o.event,event(task="rival"))
        self.assertRaises(ValueError,self.o.check,self.f)

    def test_bad_ack(self):
        for bad in (dict(is_thread=False),dict(session_id="other"),dict(message_id=""),dict(error="bad")):
            self.assertRaises(ValueError,ReviewOrigin("lab-a").acknowledge,dict(ack(),**bad))

    def test_bad_frame(self):
        for bad in (dict(command="alpha.messages"),dict(id=None),dict(method="unexpected"),
                    dict(task_id="bad"),dict(taskId="mismatch"),dict(session_id="other"),
                    dict(reply_to_message_id="wrong"),dict(params=[]),dict(id="x"*257)):
            check=ReviewOrigin("lab-a")
            check.acknowledge(ack())
            check.event(event())
            self.assertRaises(ValueError,check.check,dict(self.f,**bad))

    def test_conflicting_scope(self):
        self.arm()
        self.assertRaises(ValueError,self.o.event,dict(event(),session_id="other"))

    def test_untrusted_chat_text(self):
        self.o.acknowledge(ack())
        self.o.event(dict(event(),event="message.assistant"))
        self.assertFalse(self.o.check(self.f))

    def test_evidence_after_call(self):
        self.o.acknowledge(ack())
        self.assertFalse(self.o.check(self.f))
        self.o.event(event())
        self.assertTrue(self.o.check(dict(self.f,id="fresh")))

    def test_invalid_pinned_session(self):
        for x in (None,[],1,"","a\n"):
            self.assertRaises(ValueError,ReviewOrigin,x)

    def test_conflicting_parent_before_ack(self):
        self.o.event(event(parent="other"))
        self.o.event(event())
        self.assertRaises(ValueError,self.o.acknowledge,ack())
        self.assertTrue(self.o.closed.is_set())

    def test_task_and_parent_alias_conflicts(self):
        for extra in (dict(task_id="other"),dict(parent_message_id="other")):
            o=ReviewOrigin("lab-a")
            self.assertRaises(ValueError,o.event,dict(event(),**extra))
            self.assertTrue(o.closed.is_set())

    def test_terminal_then_reopen(self):
        self.o.acknowledge(ack())
        self.o.event(event(status="completed"))
        self.assertRaises(ValueError,self.o.event,event())
        self.assertRaises(ValueError,self.o.check,self.f)

    def test_excessive_status_events(self):
        for _ in range(256):
            self.o.event(event())
        self.assertRaises(ValueError,self.o.event,event())
        self.assertTrue(self.o.closed.is_set())

    def test_receipt_envelopes(self):
        class Link:
            @staticmethod
            def acknowledgement(reply):
                return reply["response"]
        valid=dict(ok=True,status=202,response=ack())
        self.assertEqual(_receipt(Link,valid),ack())
        nested=dict(valid,response=dict(result=ack()))
        self.assertEqual(_receipt(Link,nested),ack())
        for bad in (dict(ok=False),dict(status=400),dict(error="refused"),
                    dict(session_id="unexpected"),dict(response=dict(ok=False,result=ack())),
                    dict(response=dict(error="bad",result=ack())),
                    dict(response=dict(session_id="other",result=ack())),
                    dict(response=dict(ack(),sessionId="other")),
                    dict(response=dict(result=dict(ack(),status=403))),
                    dict(response=dict(result=None))):
            self.assertRaises(ValueError,_receipt,Link,dict(valid,**bad))

    def test_late_evidence_never_reuses_denied_id(self):
        self.o.acknowledge(ack())
        self.assertFalse(self.o.check(self.f))
        self.o.event(event())
        self.assertRaises(ValueError,self.o.check,self.f)

    def test_handoff_requires_fresh_origin(self):
        self.arm()
        next_chat=ReviewOrigin("lab-b")
        next_chat.acknowledge(dict(ack(),session_id="lab-b",message_id="wake-b"))
        next_chat.event(event(task="task-b",session="lab-b",parent="wake-b"))
        self.assertTrue(next_chat.check(dict(self.f,id="b",session_id="lab-b",task_id="task-b")))
        self.assertRaises(ValueError,next_chat.check,self.f)
