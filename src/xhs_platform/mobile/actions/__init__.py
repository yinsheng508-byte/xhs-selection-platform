"""Atomic tool facade with explicit results, no business navigation or retry loop."""
import time
from datetime import UTC, datetime

from xhs_platform.mobile.device.protocol import ActionResult, Deadline, MobileError
from xhs_platform.mobile.page_detection import PACKAGE, PAGE_TYPES, detect, popup_target

from .targets import point_valid, resolve

MUTATIONS = {'app.tap', 'app.input', 'app.swipe', 'app.back', 'popup.dismiss', 'app.shop', 'app.goods', 'app.note',
             'app.open', 'app.foreground', 'app.background', 'app.stop', 'app.launch'}


class MobileTools:
    def __init__(self, session, context=None):
        self.session = session
        self.context = context or {}

    def call(self, action, *, timeout=None, cancel=None, **params):
        s = self.session
        r = ActionResult(action, s.device_id, s.binding_id, context=self.context.copy())
        start = time.monotonic()
        acquired = s.guard.acquire(blocking=False)
        try:
            if not acquired:
                raise MobileError('DEVICE_BUSY', 'Another operation is in progress', 'conflict')
            if not self.context.get('task_id') and not self.context.get('test_run_id'):
                raise MobileError('INVALID_PAYLOAD', 'task_id or test_run_id context is required', 'validation')
            if timeout is None:
                timeout = 20 if action in ('device.connect', 'app.open', 'app.foreground', 'app.shop', 'app.goods', 'app.note', 'app.launch') else 10
            if type(timeout) not in (float, int) or not 0 < timeout <= 60:
                raise MobileError('INVALID_PAYLOAD', 'timeout must be in (0, 60]', 'validation')
            s.lifecycle_dispatched = False
            if s.sdk:
                s.sdk.sent = False
            deadline = Deadline(timeout, cancel)
            r.data = self._execute(action, params, deadline, r)
            deadline.remaining()
            r.ok = True
        except MobileError as exc:
            if (acquired and action in MUTATIONS and r.effect_state == 'not_dispatched'
                    and ((s.sdk and s.sdk.sent) or getattr(s, "lifecycle_dispatched", False))):
                r.effect_state = 'unknown'
                s.last_observation = None
            r.error = {**exc.payload(), 'effect_state': r.effect_state,
                       'device_id': s.device_id, 'context': r.context,
                       'evidence_ref': (s.last_observation or {}).get('evidence')}
            if r.postcondition == 'pending':
                r.postcondition = 'failed' if exc.code in ('POSTCONDITION_FAILED', 'APP_FOREGROUND_FAILED') else 'unknown'
        except (ValueError, TypeError, KeyError, OSError) as exc:
            # Local validation/storage errors also use the public sanitized result envelope.
            r.error = MobileError('INVALID_PAYLOAD' if not isinstance(exc, OSError) else 'EVIDENCE_WRITE_FAILED',
                                  'Invalid tool parameters or local resource unavailable', 'validation').payload()
            if r.postcondition == 'pending':
                r.postcondition = 'unknown'
            r.error.update(effect_state=r.effect_state, device_id=s.device_id, context=r.context)
        finally:
            if acquired:
                s.guard.release()
            r.finished_at = datetime.now(UTC).isoformat()
            r.elapsed_ms = int((time.monotonic() - start) * 1000)
            r.cleanup_elapsed_ms = getattr(s.sdk, 'cleanup_ms', 0)
        return r

    def _observe(self, deadline, screenshot=False):
        obs = self.session.observe(deadline, screenshot=screenshot)
        obs['page'] = detect(obs)
        return obs

    @staticmethod
    def _summary(obs):
        return {k: v for k, v in obs.items() if k not in ('xml', 'fingerprint', 'captured_monotonic')}

    def _execute(self, action, params, deadline, result):
        s = self.session
        if action == 'device.list':
            return {'devices': s.list_devices(deadline)}
        if action == 'device.status':
            return s.status(deadline)
        if action == 'device.connect':
            data = s.connect(timeout=deadline.remaining(), cancel=deadline.cancel,
                             reconcile=params.get('reconcile', False))
            result.binding_id = s.binding_id
            return data
        if action in {"app.stop", "app.launch"}:
            result.postcondition = "pending"
            data = s.native_lifecycle(action, deadline)
            result.binding_id = s.binding_id
            result.effect_state = "verified"
            result.postcondition = "satisfied"
            if action == "app.launch":
                obs = data.pop("observation")
                obs["page"] = detect(obs)
                self._safe_page(obs)
                return self._summary(obs)
            return data
        if action not in MUTATIONS | {'app.wait_for', 'screen.snapshot', 'ui.dump', 'app.current_page', 'clipboard.read', 'app.route_identity'}:
            raise MobileError('INVALID_PAYLOAD', 'Unsupported atomic action', 'validation')
        if action == 'app.wait_for':
            condition = params.get('condition', {})
            if not isinstance(condition, dict) or len(condition) != 1 or not set(condition) <= {
                    'page_type', 'package', 'selector_present', 'selector_absent'}:
                raise MobileError('INVALID_PAYLOAD', 'A single supported wait condition is required', 'validation')
            for _ in range(120):
                try:
                    observed = self._observe(deadline)
                except MobileError as exc:
                    if exc.code not in {'OBSERVATION_INCONSISTENT', 'SCREEN_UNAVAILABLE'}:
                        raise
                else:
                    if observed['page']['page_type'] == 'risk_challenge':
                        self._safe_page(observed)
                    if observed['consistent'] and not observed.get('ui_error') and self._matches(observed, condition):
                        result.observation_id = observed['observation_id']
                        result.postcondition = 'satisfied'
                        return self._summary(observed)
                if deadline.cancel is not None:
                    deadline.cancel.wait(min(.25, deadline.remaining()))
                else:
                    time.sleep(min(.25, deadline.remaining()))
            raise MobileError('ACTION_TIMEOUT', 'Wait poll budget exceeded', 'timeout')
        old = s.last_observation
        if params.get('observation_id') and (not old or old['observation_id'] != params['observation_id']
                    or old['binding_id'] != s.binding_id
                    or time.monotonic() - old['captured_monotonic'] > 2):
            raise MobileError('TARGET_STALE', 'Observation is no longer current', 'validation')
        obs = self._observe(deadline, screenshot=action == 'screen.snapshot')
        result.observation_id = obs['observation_id']
        if params.get('observation_id') and old['fingerprint'] != obs['fingerprint']:
            raise MobileError('TARGET_STALE', 'Page changed since supplied observation', 'validation')
        if action in {'screen.snapshot', 'app.current_page', 'ui.dump'}:
            data = self._summary(obs)
            if action == 'ui.dump':
                data['xml'] = obs['xml']
            return data
        if action == 'app.route_identity':
            self._safe_page(obs)
            if obs['page']['page_type'] not in ('goods_detail', 'shop_detail', 'shop_profile'):
                return {'kind': None, 'platform_id': None}
            return s.rpc('app.route_identity', {'expected': obs['after']}, deadline)
        if action == 'clipboard.read':
            self._safe_page(obs)
            return s.rpc('clipboard.read', {}, deadline)
        if action in {'app.open', 'app.foreground', 'app.background', 'app.stop', 'app.launch'}:
            return self._lifecycle(action, params, obs, deadline, result)
        self._safe_page(obs)
        if action != 'popup.dismiss' and popup_target(obs['xml']):
            raise MobileError('TARGET_OCCLUDED', 'Dismiss the identified popup explicitly first', 'validation')
        payload = {'expected': {'current': obs['after'], 'size': obs['size'],
                                'page_type': obs['page']['page_type']}}
        if action in {'app.shop', 'app.goods', 'app.note'}:
            from xhs_platform.contracts.core import platform_id
            identity = 'seller_id' if action == 'app.shop' else 'note_id' if action == 'app.note' else 'goods_id'
            payload[identity] = platform_id(params.get(identity))
        if action == 'app.tap' and params.get('goods_card'):
            if obs['page']['page_type'] not in {'search_goods_results', 'shop_detail'}:
                raise MobileError('TARGET_STALE', 'Product list page changed before dispatch', 'validation')
            from xhs_platform.contracts.core import CoreError
            from xhs_platform.mobile.goods.detail import card_anchor
            card = params['goods_card']
            try:
                anchor = card_anchor(obs, card['row'], card['rows'])
            except (CoreError, KeyError, ValueError):
                anchor = None
            if anchor is None or params.get('selector') != {'text': card['row'].get('title')}:
                raise MobileError('TARGET_STALE', 'Product card changed before dispatch', 'validation')
            payload['goods_card'] = card
        if action in {'app.tap', 'app.input'}:
            selector = params.get('selector')
            if selector:
                target = resolve(obs['xml'], obs['size'], selector, editable=action == 'app.input')
                payload.update(selector=selector, point=target['point'], bounds=target['bounds'])
            elif action == 'app.tap' and params.get('observation_id'):
                payload['point'] = point_valid(params.get('point'), obs['size'])
            else:
                raise MobileError('INVALID_PAYLOAD', 'Selector or observed point required', 'validation')
            if action == 'app.input':
                if not isinstance(params.get('text'), str) or len(params['text']) > 10000:
                    raise MobileError('INVALID_PAYLOAD', 'Bounded text is required', 'validation')
                mode = params.get('mode', 'replace')
                if mode != 'replace':
                    raise MobileError('INVALID_PAYLOAD', 'Only explicit replace/clear input is supported', 'validation')
                payload['text'] = params['text']
        if action == 'app.swipe':
            payload['start'] = point_valid(params.get('start'), obs['size'])
            payload['end'] = point_valid(params.get('end'), obs['size'])
            duration = params.get('duration', .4)
            if type(duration) not in (int, float) or not .05 <= duration <= 2:
                raise MobileError('INVALID_PAYLOAD', 'Swipe duration must be 0.05..2 seconds', 'validation')
            payload['duration'] = duration
        if action == 'popup.dismiss':
            return self._dismiss(params, obs, deadline, result)
        expected_page = 'note_detail' if action == 'app.note' else 'goods_detail' if action == 'app.goods' else params.get('expected_page')
        if expected_page and expected_page not in PAGE_TYPES:
            raise MobileError('INVALID_PAYLOAD', 'Unknown expected page type', 'validation')
        if expected_page:
            result.postcondition = 'pending'
        s.last_observation = None
        s.rpc(action, payload, deadline)
        result.effect_state = 'dispatched'
        if expected_page:
            if action in {'app.goods', 'app.note'}:
                # Android acknowledges am start before the Activity is visible.
                # Focus can also change while an observation is read. Poll only
                # observations under this same deadline; never dispatch twice.
                for _ in range(120):
                    try:
                        after = self._observe(deadline)
                    except MobileError as exc:
                        if exc.code not in {'OBSERVATION_INCONSISTENT', 'SCREEN_UNAVAILABLE'}:
                            raise
                    else:
                        result.observation_id = after['observation_id']
                        if after['page']['page_type'] == expected_page:
                            break
                        if after['page']['page_type'] == 'risk_challenge':
                            self._safe_page(after)
                    time.sleep(min(.2, deadline.remaining()))
                else:
                    raise MobileError('POSTCONDITION_FAILED', 'Requested page not reached', 'action')
            else:
                after = self._observe(deadline)
                result.observation_id = after['observation_id']
            if after['page']['page_type'] != expected_page:
                raise MobileError('POSTCONDITION_FAILED', 'Requested page not reached', 'action')
            result.postcondition, result.effect_state = 'satisfied', 'verified'
            return self._summary(after)
        return {'command_acknowledged': True}

    @staticmethod
    def _safe_page(obs):
        if not obs.get('consistent', True) or obs.get('ui_error'):
            raise MobileError('OBSERVATION_INCONSISTENT', 'A stable readable page is required', 'observation')
        page = obs['page']
        if page['page_type'] == 'risk_challenge':
            code = 'LOGIN_REQUIRED' if page['block_reason'] == 'login_required' else 'RISK_CHALLENGE'
            raise MobileError(code, 'Page requires manual handling', 'risk')
        if page['page_type'] == 'unknown':
            raise MobileError('PAGE_UNKNOWN', 'Page could not be verified', 'validation')

    @staticmethod
    def _matches(obs, condition):
        key, value = next(iter(condition.items()))
        if key == 'page_type':
            return obs['page']['page_type'] == value
        if key == 'package':
            return obs['after'].get('package') == value
        try:
            resolve(obs['xml'], obs['size'], value)
            present = True
        except MobileError as exc:
            if exc.code != 'TARGET_NOT_FOUND':
                raise
            present = False
        return present if key == 'selector_present' else not present

    def _lifecycle(self, action, params, obs, deadline, result):
        if action != 'app.background' and obs['page']['page_type'] == 'risk_challenge':
            self._safe_page(obs)
        result.postcondition = 'pending'
        response = self.session.rpc(action, {}, deadline)
        result.effect_state = 'dispatched' if response.get('dispatched') else 'not_dispatched'
        self.session.last_observation = None
        for _ in range(60):
            try:
                after = self._observe(deadline)
            except MobileError as exc:
                if exc.code not in ('OBSERVATION_INCONSISTENT', 'SCREEN_UNAVAILABLE'):
                    raise
                time.sleep(min(.2, deadline.remaining()))
                continue
            foreground = after['after'].get('package') == PACKAGE
            if after['consistent'] and foreground == (action not in ('app.background', 'app.stop')):
                result.postcondition = 'satisfied'
                if result.effect_state == 'dispatched':
                    result.effect_state = 'verified'
                result.observation_id = after['observation_id']
                return self._summary(after)
            time.sleep(min(.2, deadline.remaining()))
        raise MobileError('APP_FOREGROUND_FAILED', 'Requested foreground state not reached', 'action')

    def _dismiss(self, params, obs, deadline, result):
        selector = popup_target(obs['xml'])
        if selector is None:
            return {'noop': True, 'reason': 'no_popup'}
        target = resolve(obs['xml'], obs['size'], selector)
        self.session.last_observation = None
        self.session.rpc('popup.dismiss', {'selector': selector, 'bounds': target['bounds'],
                         'point': target['point'], 'expected': {'current': obs['after'],
                         'size': obs['size'], 'page_type': obs['page']['page_type']}}, deadline)
        result.effect_state = 'dispatched'
        result.postcondition = 'pending'
        after = self._observe(deadline)
        result.observation_id = after['observation_id']
        if popup_target(after['xml']) is not None:
            raise MobileError('POSTCONDITION_FAILED', 'Popup did not close', 'action')
        result.postcondition, result.effect_state = 'satisfied', 'verified'
        return self._summary(after)
