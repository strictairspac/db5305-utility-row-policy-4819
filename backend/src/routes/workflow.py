from fastapi import APIRouter, Depends
from sqlalchemy import text
from starlette.responses import Response

from src.config.settings import cache, engine
from src.controllers.workflow import download
from src.models.tables import audit, cases, evidence, runs
from src.schemas.workflow import CaseForm, HandoverForm, LoginForm, ReviewForm, SealVerifyForm
from src.services import domain, shifts, workflow
from src.services.security import current_user, login, operator, reviewer
from src.utils.encoding import canonical

router = APIRouter()


@router.get('/health')
def health():
    with engine.connect() as conn:
        conn.execute(text('SELECT 1')).scalar_one()
    cache.ping()
    return {'ok': True}


@router.post('/login')
def sign_in(form: LoginForm):
    return login(form.username, form.password)


@router.get('/spec')
def spec(_=Depends(current_user)):
    return domain.SPEC


@router.get('/cases')
def list_cases(_=Depends(current_user)):
    return workflow.recent(cases)


@router.post('/cases', status_code=201)
def create_case(form: CaseForm, actor=Depends(operator)):
    return workflow.make_case(form.title, form.payload, actor)


@router.get('/runs')
def list_runs(_=Depends(current_user)):
    return workflow.recent(runs)


@router.post('/cases/{case_id}/runs', status_code=202)
def start_run(case_id: int, actor=Depends(operator)):
    return workflow.enqueue(case_id, actor)


@router.get('/evidence')
def list_evidence(_=Depends(current_user)):
    return workflow.recent(evidence)


@router.get('/evidence/{identity}/download')
def export_evidence(identity: int, _=Depends(current_user)):
    return download(identity)


@router.post('/evidence/{identity}/review')
def review_evidence(identity: int, form: ReviewForm, actor=Depends(reviewer)):
    return workflow.review(identity, form.note, actor)


@router.get('/audit')
def list_audit(_=Depends(current_user)):
    return workflow.recent(audit)


@router.get('/shifts')
def list_shifts(_=Depends(current_user)):
    return shifts.list_shifts()


@router.post('/shifts/handover')
def handover_shift(form: HandoverForm, actor=Depends(reviewer)):
    return shifts.handover(actor, form.name, form.request_id)


@router.post('/shifts/{shift_id}/seal')
def issue_seal(shift_id: int, actor=Depends(reviewer)):
    return shifts.issue_seal(shift_id, actor)


@router.get('/shifts/{shift_id}/seal')
def read_seal(shift_id: int, _=Depends(current_user)):
    return shifts.read_seal(shift_id)


@router.get('/shifts/{shift_id}/seal/download')
def download_seal(shift_id: int, _=Depends(current_user)):
    data = shifts.read_seal(shift_id)
    body = canonical(data['seal'])
    return Response(body, media_type='application/json', headers={
        'Content-Disposition': f'attachment; filename="shift-seal-{shift_id}.json"'})


@router.post('/shifts/verify')
def verify_seal(form: SealVerifyForm, _=Depends(current_user)):
    return shifts.verify(form.seal, form.shift_id)
