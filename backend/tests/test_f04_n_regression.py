"""N safety floor: explicit negative tests and natural whole reply preservation."""
import pytest
from fastapi import HTTPException
from test_f04_core import FakeModel, FakeRepo
from test_f04_general import part, question, result

from app.ai.f04.service import ChatService, literal_history_coverage


@pytest.mark.parametrize('question_text,spans,expected', [
    ('الكحة بدأت امتى والنفس السريع بدأ امتى؟',['الكحة بدأت امتى','النفس السريع بدأ امتى'],True),
    ('الكحة بدأت امتى والنفس السريع بدأ امتى؟',['الكحة بدأت امتى'],False),
    ('الكحة بدأت امتى والنفس السريع بدأ امتى؟',['النفس السريع بدأ امتى','الكحة بدأت امتى'],False),
    ('الكحة بدأت امتى والنفس السريع بدأ امتى؟',['الكحة بدأت امتى','الكحة بدأت امتى'],False),
    ('بيرجع بقوة واندفاع؟',['بيرجع بقوة واندفاع؟'],True),
    ('الكحة ناشفة ولا ببلغم وبقالها قد إيه والحرارة وصلت كام وعنده حساسية؟',['الكحة ناشفة ولا ببلغم','بقالها قد إيه','عنده حساسية'],False),
    ('بما إن البول قل، قل قد إيه؟',['قل قد إيه'],True),
    ('وزنه كام؟',['زنه كام'],False),
    ('Any fever and cough?',['Any fever','cough'],True),
    ('Any fever and cough?',['Any fever','vomiting'],False),
])
def test_literal_coverage(question_text, spans, expected):
    assert literal_history_coverage(question_text, spans) is expected

@pytest.mark.asyncio
@pytest.mark.parametrize('prediction', [
    result([part('هل عنده سخونية',['fever__0'],'من يومين.')], reply=''),
    result([part('هل عنده سخونية',[],'','unknown')], reply='عنده حساسية من البنسلين.'),
    result([part('هل عنده سخونية',[],'مش عارف','unknown')], reply='مش عندي معلومة.'),
])
async def test_invalid_full_contract_rejected_without_persistence(prediction):
    repo=FakeRepo(); model=FakeModel(prediction)
    with pytest.raises(HTTPException) as exc:
        await ChatService(repo,model).send(session_id=repo.session_id,user_id=repo.owner,request=question('هل عنده سخونية؟'))
    assert exc.value.detail['code']=='AI_RESPONSE_REJECTED'
    assert not repo.events and not repo.reserved and model.calls==1

@pytest.mark.asyncio
async def test_partial_requires_explicit_uncertainty_in_whole_reply():
    repo=FakeRepo(); q='هل عنده سخونية وعنده حساسية؟'
    pred=result([part('هل عنده سخونية',['fever__0'],'من يومين.'),part('عنده حساسية',[],'','unknown')],reply='السخونية بدأت من يومين.')
    with pytest.raises(HTTPException) as exc:
        await ChatService(repo,FakeModel(pred)).send(session_id=repo.session_id,user_id=repo.owner,request=question(q))
    assert exc.value.detail['code']=='AI_RESPONSE_REJECTED'
    assert not repo.events and not repo.reserved

@pytest.mark.asyncio
async def test_whole_natural_reply_preserved_instead_of_part_assembly():
    repo=FakeRepo(); q='هل عنده سخونية وبيكح؟'
    pred=result([part('هل عنده سخونية',['fever__0'],'من يومين.'),part('بيكح',['cough__0'],'ناشفة.')],reply='السخونية بدأت من يومين، وعنده كحة ناشفة.')
    model=FakeModel(pred)
    got=await ChatService(repo,model).send(session_id=repo.session_id,user_id=repo.owner,request=question(q))
    assert got.reply==pred.reply
    assert model.last_messages[-1]['content']==q
    assert model.calls==1 and len(repo.events)==1
