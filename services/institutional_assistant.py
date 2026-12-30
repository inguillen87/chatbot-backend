"""Persisted institution knowledge used by the app and the existing chat handler."""
from copy import deepcopy
from sqlalchemy import select
from flask import current_app
from models import db, TenantProfile, TenantConfig, AuditEvent, User
from cutover_writer_fence import cutover_writer_fence_enabled
from services.constants import CONTEXTO_MUNICIPIO, ConversationState
from services.source_event_context import SOURCE_EVENT_CONTEXT_FIELDS, normalize_source_event_context
from utils.tenant_admin_access import can_manage_tenant_control_plane
from utils.auth_helpers import is_user_auth_disabled
from services.institutional_assistant_content import (
    ContentError, CONTRACT, MAX_QUESTION_CHARS, normalize_bundle, overview, digest, select_nodes, materialize_node,
    is_source_navigation, is_menu_command, advertised_choice, bundle_glossary, locality_question, conversation_locality,
)
from services.institutional_assistant_metrics import note_question_outcome
from services.institutional_assistant_easy_read import is_easy_read_command
KEY, CHANNEL = 'institutional_assistant', 'knowledge'
UI = {
    'updated': 'Actualizado el {date}', 'next_options': 'Opciones para seguir',
    'saved_save': 'Guardar para leer sin conexión', 'saved_saved': 'Guardada en este dispositivo',
    'saved_title': 'Respuestas guardadas en este dispositivo', 'saved_note': 'Guardada el {date}.',
    'saved_stale': 'Puede haber cambiado: cuando tengas conexión, abrila de nuevo.', 'saved_remove': 'Quitar de este dispositivo',
    'saved_offline': 'No hay conexión. Estas son las respuestas que guardaste en este dispositivo.',
    'saved_failed': 'Este dispositivo no pudo guardarla.',
    'checklist_open': 'Armar mi lista para llevar', 'checklist_close': 'Cerrar la lista', 'checklist_title': 'Mi lista para llevar',
    'checklist_help': 'Marcá lo que ya tenés. Queda guardado solo en este dispositivo.',
    'checklist_progress': 'Tenés {done} de {total}.', 'checklist_done': 'Ya tenés todo.', 'checklist_clear': 'Desmarcar todo',
    'checklist_share': 'Enviarme la lista por WhatsApp', 'checklist_have': 'Ya lo tengo', 'checklist_missing': 'Me falta', 'heading': 'Información y orientación', 'description': 'Consultá por tema o escribí tu pregunta.',
    'topics': 'Temas de consulta', 'sources': 'Documentos y fuentes', 'source_details': 'Consultar fuentes',
    'question': 'Escribí tu consulta', 'placeholder': '¿Sobre qué necesitás información?',
    'send': 'Consultar', 'back': 'Volver', 'home': 'Todos los temas', 'loading': 'Consultando la información…',
    'more_options': 'Más opciones', 'previous_options': 'Opciones anteriores',
    'options_page': 'Opciones: grupo {current} de {total}',
    'unknown': 'Esta información no está incluida en las fuentes disponibles. Podés elegir otro tema.',
    'unknown_choice': 'No tengo la opción {code} acá. Estas son las opciones:',
    'unknown_choice_menu': 'No tengo la opción {code} acá. Escribí MENÚ para ver los temas.',
    'unknown_in_topic': ('Esta información no está incluida en las fuentes disponibles. '
                         'Seguís en «{title}»: podés elegir una de estas opciones o escribir otra consulta.'),
    'remembered_locality': 'Te respondo para {place}. Si es otra ciudad, escribí su nombre.',
    'unknown_in_topic_no_options': ('Esta información no está incluida en las fuentes disponibles. '
                                    'Seguís en «{title}»: podés escribir otra consulta sobre este tema.'),
    'source_navigation': 'Podés consultar el catálogo de documentos en Documentos y fuentes.',
    'acronyms': 'Siglas',
    'error': 'No se pudo completar la consulta. Volvé a intentarlo o elegí un tema.',
    'retry': 'Volver a consultar', 'import': 'Incorporar conocimiento',
    'import_help': 'Cargá la versión integrada de documentos, respuestas y menús de esta organización.',
    'empty': 'Todavía no se incorporó una versión de conocimiento en este espacio.',
    'choose_file': 'Seleccionar versión', 'private': 'Uso interno', 'public': 'Disponible para consultas',
    'publish': 'Habilitar en el agente', 'retire': 'Retirar del agente', 'confirm': 'Confirmar cambio',
    'cancel': 'Cancelar', 'confirm_publish': 'Las respuestas de esta versión quedarán disponibles en el agente de esta organización.',
    'confirm_retire': 'El agente dejará de utilizar esta versión para nuevas consultas.',
    'version': 'Versión', 'preview': 'Probar respuestas', 'large_text': 'Letra grande',
    'answer': 'Respuesta', 'evidence': 'Información respaldada por documentos', 'close': 'Cerrar fuentes',
    'pending': 'El cambio no está confirmado. Consultá el estado antes de volver a intentarlo.',
    'question_metrics': 'Tablero de consultas',
    'test_battery': 'Probar una tanda de preguntas',
    'test_battery_description': ('Escribí una pregunta por renglón y mirá cuáles tienen respuesta '
                                 'en esta versión. No se guarda nada de lo que escribas.'),
    'test_battery_input': 'Preguntas, una por renglón',
    'test_battery_limit': 'Hasta {max} preguntas por tanda.',
    'test_battery_run': 'Probar', 'test_battery_stop': 'Detener',
    'test_battery_summary': '{answered} de {total} con respuesta',
    'test_battery_question': 'Pregunta', 'test_battery_result': 'Resultado', 'test_battery_topic': 'Tema',
    'test_battery_answered': 'Con respuesta', 'test_battery_uncovered': 'Sin respuesta',
    'test_battery_sources': 'Pedido de fuentes', 'test_battery_failed': 'No se pudo probar',
    'test_battery_pending': 'Pendiente',
    'import_review_current_version': 'Versión actual',
    'import_review_proposed_version': 'Versión a incorporar',
    'import_review_empty_current': 'Sin versión incorporada',
    'import_review_destination': 'Organización de destino',
    'import_review_declared_tenant': 'Organización declarada en el archivo',
    'import_review_declared_sources': 'Fuentes declaradas',
    'import_review_evaluation_only': 'Uso sólo para evaluación declarado',
    'import_review_approval_status': 'Estado de aprobación declarado (sin verificar)',
    'import_review_not_reported': 'Sin información',
    'import_review_yes': 'Sí', 'import_review_no': 'No',
    'import_review_notice': 'Vista previa local del archivo. El servidor validará el contenido al confirmar. Estas declaraciones no acreditan aprobación institucional ni vigencia.',
}
_CHANNEL_UI_KEYS = ('more_options', 'previous_options', 'options_page', 'large_text', 'source_details', 'acronyms')

def _record(tenant_id):
    return TenantConfig.query.filter_by(tenant_id=tenant_id, key=KEY, channel=CHANNEL).first()

def read_state(tenant, *, public=False):
    if getattr(tenant, 'is_active', False) is not True:
        raise ContentError('knowledge_not_available', 404)
    row = _record(tenant.id)
    state = deepcopy(row.json_value) if row else None
    if state is not None:
        if not isinstance(state, dict) or not isinstance(state.get('bundle'), dict):
            raise ContentError('knowledge_state_invalid', 503)
        bundle = state['bundle']
        if (bundle.get('tenant') != {'id': tenant.id, 'slug': tenant.slug}
            or digest(bundle) != state.get('bundle_hash') or type(state.get('generation')) is not int
            or state['generation'] < 1 or state.get('visibility') not in ('private', 'public')
            or state.get('revision') != digest({key: state.get(key) for key in ('bundle_hash','generation','visibility')})):
            raise ContentError('knowledge_state_invalid', 503)
    if public and (state is None or state.get('visibility') != 'public'):
        raise ContentError('knowledge_not_available', 404)
    return state

def workspace(tenant, state, *, editable=False, public=False):
    data = {'contract_version': CONTRACT, 'tenant': {'id': tenant.id, 'slug': tenant.slug, 'name': tenant.nombre},
        'revision': state['revision'] if state else None, 'visibility': state['visibility'] if state else 'empty',
        'can_edit': editable, 'ui': deepcopy(UI), 'knowledge': None}
    if state:
        bundle = state['bundle']
        data['knowledge'] = {**overview(bundle, public=public), 'version': bundle['version'], 'initial': materialize_node(bundle['nodes'][bundle['start']], public=public, glossary=bundle_glossary(bundle))}
        if state['visibility'] == 'public':
            from services.institutional_assistant_audio import audio_reading_capability
            from services.institutional_assistant_easy_read import easy_read_capability
            capability = audio_reading_capability()
            if capability is not None: data['audio_reading'] = capability
            easy_read = easy_read_capability()
            if easy_read is not None: data['easy_read'] = easy_read
    return data

def save_state(tenant, actor, command):
    if not isinstance(command, dict) or set(command) - {'operation', 'expected_revision', 'bundle', 'changes'}:
        raise ContentError('knowledge_command_invalid', 400)
    if 'expected_revision' not in command or command.get('operation') not in ('import', 'publish', 'retire', 'revise'):
        raise ContentError('knowledge_command_invalid', 400)
    if ('changes' in command) != (command.get('operation') == 'revise'):
        raise ContentError('knowledge_command_invalid', 400)
    operation = command['operation']
    try:
        current = db.session.execute(select(TenantProfile).where(TenantProfile.id == tenant.id)
            .with_for_update().execution_options(populate_existing=True)).scalar_one()
        fresh_actor = db.session.get(User, actor.id, populate_existing=True)
        if not current.is_active or is_user_auth_disabled(fresh_actor) or not can_manage_tenant_control_plane(fresh_actor, current):
            raise ContentError('knowledge_forbidden', 403)
        row = _record(current.id)
        if row: db.session.refresh(row)
        previous = read_state(current)
        if command['expected_revision'] != (previous['revision'] if previous else None):
            raise ContentError('knowledge_revision_conflict', 412)
        revised_nodes = None
        if operation == 'import':
            bundle = normalize_bundle(command.get('bundle'), current.id, current.slug)
            visibility = 'private'
        elif operation == 'revise':
            # A wording correction on what is stored: it replaces the content in one step and
            # keeps it as visible as it was, so a published assistant is never offline for it.
            if previous is None or 'bundle' in command:
                raise ContentError('knowledge_command_invalid', 400)
            from services.institutional_assistant_content import revise_bundle
            bundle, revised_nodes = revise_bundle(previous['bundle'], command['changes'])
            visibility = previous['visibility']
        else:
            if previous is None or 'bundle' in command:
                raise ContentError('knowledge_command_invalid', 400)
            bundle = previous['bundle']
            visibility = 'public' if operation == 'publish' else 'private'
        generation = (previous['generation'] if previous else 0) + 1
        state = {'bundle': bundle, 'bundle_hash': digest(bundle), 'generation': generation, 'visibility': visibility}
        state['revision'] = digest({'bundle_hash': state['bundle_hash'], 'generation': generation, 'visibility': visibility})
        if row is None:
            row = TenantConfig(tenant_id=current.id, key=KEY, channel=CHANNEL, json_value=state)
            db.session.add(row)
        else:
            row.json_value = state
        db.session.add(AuditEvent(event_type='institutional_knowledge.' + operation, tenant_id=current.id,
            actor_user_id=fresh_actor.id, details={'revision': state['revision'], 'generation': generation,
            'node_count': len(bundle['nodes']), 'source_hashes': [s['sha256'] for s in bundle['sources'].values()],
            **({'revised_nodes': revised_nodes, 'version': bundle['version']} if revised_nodes is not None else {}),
            **({'renewed_links': [key for key in command['changes']['renew_links'] if isinstance(key, str)][:50]}
               if operation == 'revise' and command['changes'].get('renew_links') else {})}))
        if cutover_writer_fence_enabled(current_app.config):
            raise ContentError('knowledge_maintenance', 503)
        db.session.commit()
        return workspace(current, read_state(current), editable=True)
    except ContentError:
        db.session.rollback()
        raise
    except Exception as error:
        db.session.rollback()
        raise ContentError('knowledge_write_unconfirmed', 503) from error


_NODE_DATES = {}
_LOCAL = None


def _local_day(moment):
    """The calendar day of a change as people in Argentina lived it (the trail is kept in UTC)."""
    global _LOCAL
    if moment is None:
        return None
    if _LOCAL is None:
        from zoneinfo import ZoneInfo
        _LOCAL = ZoneInfo('America/Argentina/Buenos_Aires')
    from datetime import timezone
    aware = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return aware.astimezone(_LOCAL).date().isoformat()


def node_dates(tenant_id, state):
    """When each answer last changed: the day of its last correction, else the day this version was loaded.

    Read once per published version from the trail every change leaves. It never fails an answer:
    without a trail there is simply no date to show."""
    key = (tenant_id, state['revision'])
    if key in _NODE_DATES:
        return _NODE_DATES[key]
    loaded, corrected = None, {}
    try:
        rows = (AuditEvent.query.filter(AuditEvent.tenant_id == tenant_id, AuditEvent.event_type.in_(
                    ('institutional_knowledge.import', 'institutional_knowledge.revise')))
                .order_by(AuditEvent.created_at.asc(), AuditEvent.id.asc()).all())
        for row in rows:
            day = _local_day(row.created_at)
            if row.event_type.endswith('.import'):
                loaded, corrected = day, {}
                continue
            details = row.details if isinstance(row.details, dict) else {}
            for node_id in details.get('revised_nodes') or []:
                if isinstance(node_id, str) and day:
                    corrected[node_id] = day
    except Exception:
        current_app.logger.warning('institutional_node_dates_unavailable')
        return {'loaded': None, 'corrected': {}}
    if len(_NODE_DATES) > 32:
        _NODE_DATES.clear()
    _NODE_DATES[key] = {'loaded': loaded, 'corrected': corrected}
    return _NODE_DATES[key]


def _date_nodes(nodes, tenant_id, state):
    """Each answer says how fresh it is. The menu of topics is not an answer and carries no date."""
    dates = node_dates(tenant_id, state)
    for node in nodes:
        if node['id'] == state['bundle']['start']:
            continue
        day = dates['corrected'].get(node['id']) or dates['loaded']
        if day:
            node['updated_at'] = day
            node['updated_by'] = 'correction' if node['id'] in dates['corrected'] else 'publication'
    return nodes


HISTORY_UI = {'title': 'Historial de cambios', 'intro': 'Qué se cambió en las respuestas y cuándo. Lo más reciente primero.',
    'empty': 'Todavía no hay cambios registrados.', 'current': 'Versión vigente', 'topics_one': '1 tema', 'topics_many': '{n} temas',
    'more': 'y {n} más', 'removed': 'tema que ya no está', 'by': 'por {name}', 'show': 'Ver los temas', 'failed': 'No se pudo cargar el historial.',
    'operations': {'import': 'Se cargó una versión nueva', 'publish': 'Se publicó', 'retire': 'Se dejó de publicar',
                   'revise': 'Se corrigieron respuestas'},
    'links_renewed_one': 'Se confirmó que 1 enlace sigue funcionando', 'links_renewed_many': 'Se confirmó que {n} enlaces siguen funcionando'}


def knowledge_history(tenant, state, *, limit=20):
    """What changed in the answers and when, for the organization's own team: newest first.

    Read from the audit trail every change already leaves. It never shows an e-mail: only the
    first name of who made the change, when the account has one."""
    rows = (AuditEvent.query.filter(AuditEvent.tenant_id == tenant.id, AuditEvent.event_type.like('institutional_knowledge.%'))
            .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(limit).all())
    nodes = state['bundle']['nodes'] if state else {}
    ids = {row.actor_user_id for row in rows if row.actor_user_id}
    names = {}
    for user in (User.query.filter(User.id.in_(ids)).all() if ids else []):
        first = str(user.name or '').strip().split(' ')[0]
        names[user.id] = first[:40] if first and '@' not in first else None
    entries = []
    for row in rows:
        operation = row.event_type.split('.', 1)[1]
        if operation not in HISTORY_UI['operations']:
            continue
        details = row.details if isinstance(row.details, dict) else {}
        revised = [key for key in (details.get('revised_nodes') or []) if isinstance(key, str)]
        version = details.get('version')
        renewed = details.get('renewed_links') if isinstance(details.get('renewed_links'), list) else []
        label = HISTORY_UI['operations'][operation]
        if operation == 'revise' and renewed and not revised:
            label = HISTORY_UI['links_renewed_one'] if len(renewed) == 1 else HISTORY_UI['links_renewed_many'].replace('{n}', str(len(renewed)))
        entries.append({'at': row.created_at.isoformat() if row.created_at else None, 'operation': operation,
            'label': label, 'version': version if isinstance(version, str) else None,
            'topic_count': len(revised),
            'topics': [{'id': key, 'title': nodes[key]['title'] if key in nodes else None} for key in revised[:50]],
            'current': bool(state) and details.get('revision') == state['revision'], 'by': names.get(row.actor_user_id)})
    return {'contract_version': 'chatboc.institutional_history.v1', 'tenant': {'id': tenant.id, 'slug': tenant.slug},
            'entries': entries, 'ui': deepcopy(HISTORY_UI)}


def _economy_selection(bundle, question, node_id):
    """Low-cost providers first, when the operator turned that on. None means: use the main path."""
    import os
    if str(os.getenv('LLM_ECONOMY_FIRST') or '').strip().lower() not in {'1', 'true', 'yes', 'on'}:
        return None
    try:
        from services.institutional_assistant_content import compact_selection
        from services.llm_reserve_providers import generate_reserve_text, reserve_available
        if not reserve_available():
            return None
        return compact_selection(bundle, question, node_id, lambda system, user: generate_reserve_text(
            system, user, temperature=0.1, json_output=True, timeout_seconds=7))
    except Exception:
        return None

def answer(tenant, command, *, public=False, selector=None, actor=None):
    if not isinstance(command, dict) or set(command) - {'revision', 'node_id', 'question', 'locality'}:
        raise ContentError('knowledge_command_invalid', 400)
    state = read_state(tenant, public=public)
    if state is None or command.get('revision') != state['revision']:
        raise ContentError('knowledge_revision_conflict', 412)
    from utils.auth_helpers import auth_session_version
    actor_id = getattr(actor, 'id', None)
    session_version = auth_session_version(actor) if actor_id else None
    if actor_id and (is_user_auth_disabled(actor) or not can_manage_tenant_control_plane(actor, tenant)):
        raise ContentError('knowledge_forbidden', 403)
    bundle = state['bundle']
    node_id = command.get('node_id', bundle['start'])
    if not isinstance(node_id, str) or node_id not in bundle['nodes']:
        raise ContentError('knowledge_node_not_found', 400)
    question = command.get('question')
    called = question is not None
    navigation = called and is_source_navigation(question)
    # Explicit UI commands typed instead of pressed: the complete label of an
    # option displayed on this node (the start menu's topics when it is the
    # start node), then the bounded menu vocabulary. The node's own option keeps
    # its published target. Anything else, including partial labels and labels
    # not on screen, goes to the selector with the current topic.
    # "Explicámelo más simple" re-reads the current answer: the reader asks
    # for its easy-read version (a separate, verified request).
    easy_read = called and not navigation and is_easy_read_command(question)
    chosen = node_id if easy_read else None
    if called and not navigation and not easy_read:
        chosen = (advertised_choice(bundle, question, [node_id])
                  or (bundle['start'] if is_menu_command(question) else None))
    consumed = None
    if navigation:
        nodes = []
    elif chosen is not None:
        nodes = [deepcopy(bundle['nodes'][chosen])]
    elif called:
        located = locality_question(bundle, question, command.get('locality'))
        economy_ids = None
        from services.llm_usage_meter import measure_llm_usage, summarize
        # What interpreting this question consumed: counts of the model calls, nothing of the question.
        with measure_llm_usage() as model_calls:
            if selector is None:
                from services.llm_utils import llamar_llm_para_json_estructurado
                selector = llamar_llm_para_json_estructurado
                economy_ids = _economy_selection(bundle, located, node_id)
            try:
                nodes = ([deepcopy(bundle['nodes'][key]) for key in economy_ids] if economy_ids is not None
                         else select_nodes(bundle, located, node_id, selector))
            except ContentError as error:
                if error.code == 'knowledge_interpretation_unavailable':
                    note_question_outcome(state['revision'], node_id, 'unavailable', usage=summarize(model_calls))
                raise
        consumed = summarize(model_calls)
        if not nodes and node_id != bundle['start']:
            # Inside a topic the interpreter leans on continuity and can miss a
            # question that names another published topic outright (live, 9/12:
            # «dónde tramito el módulo alimentario», asked inside the CUD topic,
            # was reported as unknown). Word match on the question as typed; a
            # match on the topic already open changes nothing: that stays unknown.
            from services.institutional_assistant_content import reserve_selection
            elsewhere = reserve_selection(bundle, question, bundle['start'])
            if elsewhere and node_id not in elsewhere:
                nodes = [deepcopy(bundle['nodes'][key]) for key in elsewhere]
    else:
        nodes = [deepcopy(bundle['nodes'][node_id])]
    db.session.expire_all()
    latest = read_state(tenant, public=public)
    if actor_id:
        from services.auth_session_lifecycle import request_auth_session_active
        refreshed_actor = db.session.get(User, actor_id, populate_existing=True)
        if (refreshed_actor is None or is_user_auth_disabled(refreshed_actor)
            or not can_manage_tenant_control_plane(refreshed_actor, tenant)
            or auth_session_version(refreshed_actor) != session_version
            or not request_auth_session_active(actor_id)):
            raise ContentError('knowledge_forbidden', 403)
    if latest is None or latest['revision'] != state['revision']:
        raise ContentError('knowledge_revision_conflict', 412)
    glossary = bundle_glossary(state['bundle'])
    result = {'contract_version': CONTRACT, 'tenant': {'id': tenant.id, 'slug': tenant.slug},
        'revision': state['revision'], 'nodes': _date_nodes([materialize_node(n, public=public, glossary=glossary) for n in nodes], tenant.id, state),
        'text': UI['unknown'] if not nodes else '\n\n'.join(n['text'] for n in nodes),
        'selection_performed': called and not navigation and chosen is None, 'business_writes_performed': False}
    if navigation:
        result.update(result_type='source_navigation', text=UI['source_navigation'],
                      sources=overview(latest['bundle'], public=public)['sources'])
    if easy_read:
        result['easy_read_requested'] = True
    if called:
        # Canonical identifiers of a delivered result only; the question is not kept.
        note_question_outcome(state['revision'], node_id,
            'sources' if navigation else 'typed_navigation' if chosen is not None
            else 'answered' if nodes else 'uncovered', [node['id'] for node in result['nodes']], usage=consumed)
    return result

def _channel_source_label(source):
    label = source['title']
    if source.get('format') == 'text':
        label += ' · texto extraído'
    elif source.get('format') == 'jpeg':
        label += ' · imagen'
    else:
        label += ' · ' + ', '.join(str(p) for p in source['pages'])
    if source.get('printed_year') is not None:
        label += ' · edición ' + str(source['printed_year'])
    if source.get('review_status') == 'conflict':
        label += ' · fuentes por conciliar'
    elif source.get('review_status') in ('unreviewed', 'needs_review'):
        label += ' · revisión pendiente'
    return label


_EMPTY_MUNICIPAL_FORM_FIELDS = frozenset((
    'categoria', 'descripcion', 'ubicacion', 'nombre_ciudadano',
    'telefono_ciudadano', 'email_ciudadano', 'dni_ciudadano',
    'nombre', 'telefono', 'email', 'dni',
))


def _empty_known_municipal_form(value):
    # Unknown fields and malformed values remain operational, even when falsy.
    return (isinstance(value, dict) and set(value) <= _EMPTY_MUNICIPAL_FORM_FIELDS
        and all(item is None or (isinstance(item, str) and not item.strip())
            for item in value.values()))


def _inert_initial_municipal_context(value):
    """Only the known empty form and normalized routing identifiers are inert."""
    allowed = set(SOURCE_EVENT_CONTEXT_FIELDS) | {
        'estado_conversacion', 'datos_reclamo', 'historial_conversacion', 'id_ticket_creado'}
    if not set(value) <= allowed or value.get('estado_conversacion') not in (None, 'inicio'):
        return False
    source = {key: value[key] for key in SOURCE_EVENT_CONTEXT_FIELDS if key in value}
    if source != normalize_source_event_context(source):
        return False
    return (value.get('id_ticket_creado') is None
        and ('datos_reclamo' not in value or _empty_known_municipal_form(value['datos_reclamo']))
        and ('historial_conversacion' not in value or isinstance(value['historial_conversacion'], list)))


def _active_operational_context(context):
    """General municipal history is not an unfinished operation."""
    if not isinstance(context, dict): return False
    if any(context.get(key) for key in (
        'active_ticket_id', 'ticket_id', 'contexto_pyme_v2',
        'human_chat_in_progress', 'live_chat_ticket_id', 'live_chat_estado',
        'live_chat_socket_room', 'live_chat_status',
    )):
        return True
    for key in (CONTEXTO_MUNICIPIO, 'contexto_municipio'):
        value = context.get(key)
        if not value: continue
        if not isinstance(value, dict):
            return True
        # Idempotent institutional turns also bind routing identifiers here.
        # Their presence does not create an operation or a conversation state.
        if _inert_initial_municipal_context(value):
            continue
        # Preserve unknown/legacy states and every waiting flow.
        if value.get('estado_conversacion') != ConversationState.CONVERSACION_GENERAL_LLM.name:
            return True
        if any(value.get(field) for field in (
            'active_ticket_id', 'ticket_id', 'id_ticket_creado', 'reclamo_flow_v2',
            'expected_fields_llm_reclamo', 'expected_fields_llm_sugerencia',
            'esperando_info_llm', 'esperando_info_llm_reclamo', 'esperando_info_llm_sugerencia',
            'human_chat_in_progress', 'live_chat_ticket_id', 'live_chat_estado',
            'live_chat_socket_room', 'live_chat_status',
        )):
            return True
        for field in ('datos_parciales_llm_reclamo', 'datos_parciales_llm_sugerencia'):
            if value.get(field) and not _empty_known_municipal_form(value[field]):
                return True
    return False


def _institutional_reply_code(text):
    """Accept only numeric menu input, including a single Unicode keycap digit."""
    value = text.strip()
    if value.isascii() and value.isdecimal():
        return value
    # Keyboards may emit the keycap with or without the emoji variation selector.
    # This is an input format, not an inferred intent; advertised choices below
    # remain the authority for the current tenant, node and revision.
    if len(value) in (2, 3) and value[0] in '0123456789' and value[1:] in ('\u20e3', '\ufe0f\u20e3'):
        return value[0]
    if value == '\U0001f51f':  # keycap ten, offered by numbered menus of ten options
        return '10'
    return None


def maybe_handle_institutional_question(question, owner, session=None, *, audio_question=False):
    """Existing responder integration. Tenant comes from the resolved owner, not text."""
    if not isinstance(question, (str, dict)): return None
    owner_id, tenant_id = getattr(owner, 'id', None), getattr(owner, 'tenant_id', None)
    if not owner_id: return None
    if tenant_id is not None:
        tenant = db.session.get(TenantProfile, tenant_id)
    else:
        # Resolve only an unambiguous, existing owner relationship. Never guess
        # a tenant from an incoming message or replace a contradictory identity.
        candidates = TenantProfile.query.filter(
            (TenantProfile.municipio_id == owner_id) | (TenantProfile.pyme_id == owner_id)
        ).limit(2).all()
        tenant = candidates[0] if len(candidates) == 1 else None
    if tenant is None or owner_id not in (tenant.municipio_id, tenant.pyme_id): return None
    try:
        state = read_state(tenant, public=True)
    except ContentError as error:
        if error.status == 404: return None
        return {'message_body': UI['error'], 'fuente': 'institutional_knowledge_unavailable'}
    if session is not None and getattr(session, 'tenant_id', None) not in (None, tenant.id): return None
    text = question if isinstance(question, str) else question.get('pregunta', question.get('text', ''))
    if not isinstance(text, str): return None
    if isinstance(question, dict) and (question.get('action_id') or question.get('action')):
        text = question.get('action_id') or question.get('action')
        if not isinstance(text, str) or not text.startswith('knowledge:'): return None
    # Preserve the existing municipal alias for iniciar_reclamo. Match the
    # complete command only; questions and negations remain corpus questions.
    if (tenant.tipo == 'municipio' and tenant.municipio_id == owner_id
        and text.strip().casefold() == 'iniciar un reclamo'):
        return None
    context = getattr(session, 'context_data', None) or {}
    if _active_operational_context(context) and not text.startswith('knowledge:'):
        return None
    # The byte adapter has already transcribed this web note. Only a resolved,
    # published informational corpus applies the question limit; human rooms,
    # operational flows and generic chat retain their existing contracts.
    # Never truncate a transcript or suggest retrying the identical long note.
    if audio_question is True and len(text.strip()) > MAX_QUESTION_CHARS:
        from services.tdf_meta_audio import audio_error_message
        return {'message_body': audio_error_message('tdf_audio_question_too_long'),
            'message_type': 'text', 'fuente': 'audio_transcription_failed',
            'reason_code': 'tdf_audio_question_too_long', 'skip_audio_generation': True}
    command = {'revision': state['revision'], 'node_id': state['bundle']['start']}
    unknown_choice = None
    previous = context.get('institutional_knowledge', {}) if isinstance(context, dict) else {}
    if not isinstance(previous, dict): previous = {}
    if text.startswith('knowledge:'):
        parts = text.split(':')
        if len(parts) != 3 or parts[1] != state['revision'][:16] or parts[2] not in state['bundle']['nodes']:
            return {'message_body': UI['error'], 'fuente': 'institutional_knowledge_stale'}
        command['node_id'] = parts[2]
    elif text.strip().lower() not in ('', 'menu', 'menú', 'inicio', '__init__'):
        # Text-only WhatsApp menus carry an explicit reply code. Resolve it
        # solely against the displayed node and current persisted revision;
        # free-form language still goes through the existing LLM selector.
        reply_code = _institutional_reply_code(text)
        is_reply_code = reply_code is not None
        known_context = previous.get('revision') == state['revision'] and previous.get('node_id') in state['bundle']['nodes']
        if is_reply_code:
            advertised = previous.get('reply_choices')
            merged = previous.get('reply_merged') is True and previous.get('reply_node_id') is None
            if (not known_context or not isinstance(advertised, dict)
                    or (not merged and previous.get('reply_node_id') != previous['node_id'])):
                return {'message_body': UI['error'], 'fuente': 'institutional_knowledge_stale'}
            # The number is read against what was shown: the options of this message
            # (numbered 1..N on screen, whatever their published codes) and, when it
            # is not there, the menu shown just before (UX review, 16/12: «6» after an
            # answer that only offered 0 and 9 meant the sixth option of the menu above).
            target = advertised.get(reply_code)
            offered = (set(state['bundle']['nodes']) if merged
                       else {a['target'] for a in state['bundle']['nodes'][previous['node_id']]['actions']})
            if target not in offered:
                earlier, earlier_node = previous.get('reply_previous'), previous.get('reply_previous_node_id')
                target = earlier.get(reply_code) if isinstance(earlier, dict) else None
                node = state['bundle']['nodes'].get(earlier_node) if isinstance(earlier_node, str) else None
                if node is None or target not in {a['target'] for a in node['actions']}:
                    target = None
            if target is None and merged:
                # Options gathered from several topics cannot be shown again as one menu.
                return {'message_body': UI['unknown_choice_menu'].format(code=reply_code),
                        'fuente': 'institutional_knowledge_unknown_choice'}
            if target is None:
                # Never «that information is not in the sources» for a number: say the
                # option is not here and show the ones that are.
                unknown_choice = reply_code
                command['node_id'] = previous['reply_node_id']
            else:
                command['node_id'] = target
        else:
            command['question'] = text
        if known_context and not is_reply_code:
            command['node_id'] = previous['node_id']
            # «Más simple» re-reads the answer that was shown, not the menu that
            # came with it (WhatsApp, 9/12: it returned the original unchanged).
            if is_easy_read_command(text) and previous.get('answer_node_id') in state['bundle']['nodes']:
                command['node_id'] = previous['answer_node_id']
    # The city of this conversation: named in the message or remembered from an
    # earlier turn. It accompanies a typed question; it is never asked for.
    locality = conversation_locality(state['bundle'], previous.get('locality'), text=command.get('question'))
    if locality and command.get('question') is not None:
        command['locality'] = locality
    try:
        result = answer(tenant, command, public=True)
    except ContentError:
        return {'message_body': UI['error'], 'fuente': 'institutional_knowledge_unavailable'}
    if result.get('result_type') == 'source_navigation':
        # Catalog metadata is not evidence for a fabricated answer/node. Public
        # projection retains the existing document ACL and never exposes origins.
        sources = result['sources']
        lines = []
        for source in sources[:8]:
            label = source['title']
            visibility = source.get('document_visibility')
            if visibility == 'private': label += ' · documento de uso interno'
            elif visibility == 'public': label += ' · acceso público habilitado'
            lines.append('• ' + label)
        if len(sources) > 8:
            lines.append('Y ' + str(len(sources) - 8) + ' fuentes más en el catálogo del asistente web.')
        for source in sources[:8]:
            link = source['title'] + ': ' + source['url'] if source.get('url') else None
            if link and len(result['text']) + len('\n'.join(lines)) + len(link) + 4 <= 3500:
                lines.append(link)
        return {'message_body': result['text'] + '\n\n' + '\n'.join(lines),
            'message_type': 'text', 'fuente': 'institutional_knowledge_sources',
            'knowledge_sources': deepcopy(sources), 'knowledge_tenant': deepcopy(result['tenant']),
            'knowledge_ui': {key: UI[key] for key in ('sources', 'source_details', 'large_text')},
            'context_revision': result['revision']}
    nodes = result['nodes']
    unknown_question = not nodes and command.get('question') is not None
    unknown_title = None
    if unknown_question:
        # A published corpus remains the authority for informational questions.
        # Empty selection must not ask another model to invent a free-form answer.
        # Inside a single displayed topic, re-read that canonical node so the
        # person keeps it and its choices (for example another locality);
        # otherwise re-read the start menu. Same revision, no selection.
        topic = state['bundle']['nodes'].get(command['node_id'])
        keep_topic = (topic is not None and command['node_id'] != state['bundle']['start']
                      and previous.get('reply_node_id') == command['node_id'])
        try:
            result = answer(tenant, {'revision': state['revision'],
                'node_id': command['node_id'] if keep_topic else state['bundle']['start']}, public=True)
        except ContentError:
            return {'message_body': UI['error'], 'fuente': 'institutional_knowledge_unavailable'}
        nodes = result['nodes']
        if keep_topic:
            unknown_title = topic['title']
    citations, choices, links = [], [], []
    for node in nodes:
        links.extend(node.get('links', []))
        for source in node['sources']:
            label = _channel_source_label(source)
            if label not in citations: citations.append(label)
        for choice in node['actions']:
            if not any(a['target'] == choice['target'] and a['label'] == choice['label'] for a in choices): choices.append(choice)
    numeric = lambda c: len(c['code']) <= 3 and c['code'].isascii() and c['code'].isdecimal()
    shown_codes = {}
    reserved = ('0', '9')  # contact and menu: the same number in every menu
    if len(nodes) == 1:
        # Numbers on screen run 1..N with no gaps; 0 and 9 keep their fixed meaning
        # (contact and menu) and go last, in every menu (UX review, 16/12: a menu
        # numbered 1, 2, 3, 5, 6, 9 read as if an option were missing).
        ordinary = [c for c in choices if numeric(c) and c['code'] not in reserved]
        fixed = sorted((c for c in choices if numeric(c) and c['code'] in reserved), key=lambda c: c['code'])
        if len(ordinary) < 9:
            choices = ordinary + [c for c in choices if not numeric(c)] + fixed
            shown_codes = {id(c): str(position) for position, c in enumerate(ordinary, 1)}
            shown_codes.update({id(c): c['code'] for c in fixed})
        else:
            shown_codes = {id(c): c['code'] for c in choices if numeric(c)}
    reply_choices = {shown_codes[id(c)]: c['target'] for c in choices if id(c) in shown_codes}
    merged_codes = {}
    if len(nodes) > 1 and choices:
        # Options gathered from several topics share codes («1» in each); number
        # them 1..N here so a text-only reader can still answer with a number.
        merged_codes = {index: str(position) for position, index in enumerate(range(len(choices)), 1)}
        reply_choices = {merged_codes[index]: c['target'] for index, c in enumerate(choices)}
    if session is not None and nodes:
        context = deepcopy(getattr(session, 'context_data', None) or {})
        context['institutional_knowledge'] = {'revision': state['revision'], 'node_id': nodes[-1]['id'],
            'reply_node_id': nodes[0]['id'] if len(nodes) == 1 else None, 'reply_choices': reply_choices}
        # The menu shown just before stays readable by number for one more turn.
        if (len(nodes) == 1 and previous.get('revision') == state['revision']
                and isinstance(previous.get('reply_choices'), dict) and previous.get('reply_choices')):
            if previous.get('reply_node_id') not in (None, nodes[0]['id']):
                context['institutional_knowledge']['reply_previous'] = dict(previous['reply_choices'])
                context['institutional_knowledge']['reply_previous_node_id'] = previous['reply_node_id']
            elif previous.get('reply_node_id') == nodes[0]['id'] and isinstance(previous.get('reply_previous'), dict):
                context['institutional_knowledge']['reply_previous'] = dict(previous['reply_previous'])
                context['institutional_knowledge']['reply_previous_node_id'] = previous.get('reply_previous_node_id')
        if merged_codes:
            context['institutional_knowledge']['reply_merged'] = True
        if nodes[0]['id'] != nodes[-1]['id']:
            # An answer shown with its topic menu: «más simple» re-reads the answer.
            context['institutional_knowledge']['answer_node_id'] = nodes[0]['id']
        locality = conversation_locality(state['bundle'], locality, node_ids=[n['id'] for n in nodes] if len(nodes) == 1 else ())
        if locality:
            context['institutional_knowledge']['locality'] = locality
        session.context_data = context
    buttons = [{'texto': c['label'], 'action_id': 'knowledge:' + state['revision'][:16] + ':' + c['target'],
        **({'reply_code': merged_codes[index]} if merged_codes
           else {'reply_code': shown_codes[id(c)]} if id(c) in shown_codes else {})} for index, c in enumerate(choices)]
    if unknown_choice is not None:
        return {'message_body': UI['unknown_choice'].format(code=unknown_choice),
            'botones': buttons,
            'message_type': 'interactive_buttons' if buttons else 'text',
            'fuente': 'institutional_knowledge_unknown_choice',
            'knowledge_tenant': {'id': tenant.id, 'slug': tenant.slug},
            'context_revision': state['revision']}
    if unknown_question:
        notice = UI['unknown']
        if unknown_title:
            notice = UI['unknown_in_topic' if buttons else 'unknown_in_topic_no_options'].format(title=unknown_title)
        return {'message_body': notice,
            'botones': buttons,
            'message_type': 'interactive_buttons' if buttons else 'text',
            'fuente': 'institutional_knowledge_unknown_question',
            'knowledge_tenant': {'id': tenant.id, 'slug': tenant.slug},
            'context_revision': state['revision']}
    from services.institutional_assistant_audio import audio_reading_capability
    from services.institutional_assistant_easy_read import EASY_READ, easy_read_capability, easy_read_node
    capability = audio_reading_capability()
    easy_read = easy_read_capability()
    body = result['text']
    locality_note = None
    # A city remembered from an earlier turn shaped this answer: say so, so the
    # person is not surprised and knows how to change it (persona test, 9/12).
    asked = command.get('question')
    if (locality and isinstance(asked, str) and locality == previous.get('locality')
            and conversation_locality(state['bundle'], None, text=asked) is None
            and not result.get('easy_read_requested') and nodes and nodes[0]['id'] != state['bundle']['start']
            and locality.casefold() in body.casefold()):
        locality_note = UI['remembered_locality'].format(place=locality)
        body = locality_note + '\n\n' + body
    easy_read_text = None
    easy_read_failed = False
    if result.get('easy_read_requested') and len(nodes) == 1 and nodes[0]['id'] != state['bundle']['start']:
        # Typed "explicámelo más simple" (web chat and WhatsApp): the verified
        # easy-read version of the current answer, or the original with a notice.
        try:
            easy_read_text = easy_read_node(tenant, state, nodes[0]['id'])
            body = easy_read_text + '\n\n' + EASY_READ['disclosure']
        except ContentError:
            body = EASY_READ['error'] + '\n\n' + result['text']
            easy_read_failed = True
    return {'message_body': body + ''.join('\n\n' + l['label'] + ': ' + l['url'] for l in links)
        + ('\n\n' + UI['sources'] + ':\n' + '\n'.join(citations) if citations else ''),
        'message_type': 'interactive_buttons' if choices else 'text',
        'botones': buttons,
        'knowledge_sources': [s for n in nodes for s in n['sources']],
        'knowledge_tenant': deepcopy(result['tenant']), 'knowledge_nodes': deepcopy(nodes),
        'knowledge_ui': {key: UI[key] for key in _CHANNEL_UI_KEYS},
        **({'knowledge_audio_reading': capability} if capability is not None else {}),
        **({'knowledge_easy_read': easy_read} if easy_read is not None else {}),
        **({'knowledge_easy_read_text': easy_read_text} if easy_read_text is not None else {}),
        **({'knowledge_locality_note': locality_note} if locality_note else {}),
        **({'knowledge_easy_read_error': EASY_READ['error']} if easy_read_failed else {}),
        'fuente': 'institutional_knowledge', 'context_revision': state['revision']}
