"""Pure page classification. UI observations are evidence, coordinates are not identity."""
from xhs_platform.mobile.device.observation import parse_ui
from xhs_platform.mobile.device.protocol import MobileError

PACKAGE = 'com.xingin.xhs'
PAGE_TYPES = ('home', 'search_input', 'search_assistant', 'search_goods_results', 'search_notes_results',
              'goods_detail', 'note_detail', 'user_profile', 'shop_profile', 'shop_detail',
              'risk_challenge', 'unknown')


def detect(observation):
    result = {'page_type': 'unknown', 'reasons': [], 'block_reason': None, 'rule_version': 'g01-1', 'content_state': 'unknown'}
    if not observation.get('consistent', True):
        result['reasons'] = ['inconsistent_observation']
        return result
    try:
        root = parse_ui(observation.get('xml'))
    except MobileError:
        result['reasons'] = ['invalid_ui']
        return result
    current = observation.get('after', {})
    if current.get('package') != PACKAGE:
        result['reasons'] = ['other_foreground_package']
        return result
    nodes = list(root.iter('node'))
    labels = {(n.get('text') or n.get('content-desc') or '').strip() for n in nodes}
    login = {'登录/注册', '手机号登录', '验证码登录', '立即登录', '暂不登录', '登录', '登录后继续'}
    risk = {'验证码', '滑块', '请完成安全验证', '请验证', '安全验证', '拖动滑块', '访问受限', '账号异常', '账号异常，请稍后重试', '安全限制', '请求过于频繁', '操作频繁'}
    if labels & (login | risk):
        result.update(page_type='risk_challenge', reasons=['blocking_ui_control'],
                      block_reason='login_required' if labels & login else 'security_challenge')
        return result
    activity = current.get('activity', '')
    selected = {label for n in nodes if n.get('selected') == 'true'
                for c in n.iter('node')
                for label in (c.get('text'), c.get('content-desc')) if label}
    network_error = {'网络好像断了，请检查手机是否联网', '重新加载'} <= labels
    nav_goods = any('ActionBar$Tab' in n.get('class', '') and n.get('selected') == 'true'
                    and any(c.get('text') == '商品' for c in n.iter('node')) for n in nodes)
    if 'Search' not in activity and '商品' in selected and {'综合', '销量'} <= labels:
        result['reasons'] = ['activity_ui_conflict']
        return result
    if activity == 'com.xingin.search_agent_page.SearchAgentPageActivity' and '问一问' in labels and any('接着问' in label for label in labels):
        result.update(page_type='search_assistant', reasons=['search_assistant_activity', 'question_ui'])
    elif 'Search' in activity:
        goods_ready = ({'综合', '销量'} <= labels
                       or '综合' in selected and any('已售' in x for x in labels))
        scrolled_goods = (sum('已售' in x for x in labels) >= 2
                          and any(x.startswith('¥') for x in labels))
        if ('商品' in selected and goods_ready or scrolled_goods
                or nav_goods and {'搜索', '返回'} <= labels):
            result.update(page_type='search_goods_results', reasons=['search_activity', 'selected_goods_navigation', 'search_or_sort_controls'],
                          content_state='network_error' if network_error else ('ready' if goods_ready or scrolled_goods else 'loading'))
        elif selected & {'笔记', '全部', '图文', '视频'} and not ('商品' in selected):
            result.update(page_type='search_notes_results', reasons=['search_activity', 'selected_notes_tab'])
        elif any('EditText' in n.get('class', '') and (n.get('focused') == 'true'
                 or {'搜索', '返回'} <= labels and labels & {'历史记录', '猜你想搜'}) for n in nodes):
            result.update(page_type='search_input', reasons=['search_activity', 'search_editable_control'])
    elif 'GoodsDetail' in activity and {'分享至', '复制链接', '关闭'} <= labels:
        result.update(page_type='goods_detail', reasons=['goods_detail_activity', 'goods_share_controls'], surface='goods_share')
    elif 'GoodsDetail' in activity and any('已售' in x or '购买' in x for x in labels):
        result.update(page_type='goods_detail', reasons=['goods_detail_activity', 'goods_ui'])
    elif 'ShopDetail' in activity and (any('店铺' in x or '销量' in x for x in labels)
                                      or {'网络异常', '刷新重试'} <= labels):
        result.update(page_type='shop_detail', reasons=['shop_activity', 'shop_ui'],
                      content_state='network_error' if {'网络异常', '刷新重试'} <= labels else 'ready')
    elif any(t in activity for t in ('NoteDetail', 'DetailFeed', 'NoteFeed')) and labels & {'评论', '说点什么...'}:
        result.update(page_type='note_detail', reasons=['note_activity', 'comment_ui'])
    elif any(t in activity for t in ('UserActivity', 'UserProfile', 'NewOtherUser')) and (
        ('店铺' in selected or '已选定店铺' in labels) and {'综合', '销量'} <= labels
    ):
        result.update(page_type='shop_profile', reasons=['profile_activity', 'selected_shop_tab'],
                      content_state='network_error' if network_error else 'ready')
    elif any(t in activity for t in ('UserActivity', 'UserProfile', 'NewOtherUser')) and {'关注', '粉丝'} <= labels:
        result.update(page_type='user_profile', reasons=['profile_activity', 'profile_ui'])
    elif any(t in activity for t in ('IndexActivity', 'MainActivity')) and {'首页', '我'} <= labels:
        result.update(page_type='home', reasons=['home_activity', 'home_navigation'])
    if result['page_type'] == 'unknown':
        result['reasons'] = ['insufficient_page_evidence']
    return result


def popup_target(xml):
    """Return one ordinary dialog close selector, never a login/permission/payment button."""
    root = parse_ui(xml)
    dialogs = [n for n in root.iter('node') if 'Dialog' in n.get('class', '')
               or any(word in n.get('resource-id', '').lower() for word in ('dialog', 'popup', 'modal'))]
    if not dialogs:
        return None
    candidates = []
    for dialog in dialogs:
        labels = {(n.get('text') or n.get('content-desc') or '').strip() for n in dialog.iter('node')}
        if any(any(word in label for word in ('登录', '验证码', '安全验证', '支付', '授权', '权限'))
               for label in labels):
            raise MobileError('POPUP_UNSUPPORTED', 'Dialog requires manual handling', 'validation')
        if not labels & {'提示', '温馨提示', '广告', '版本更新', '推荐'}:
            continue
        for node in dialog.iter('node'):
            if (node.get('text') or node.get('content-desc')) not in {'关闭', '知道了', '暂不', '取消', '下次再说'}:
                continue
            if node.get('resource-id'):
                selector = {'resourceId': node.get('resource-id')}
            elif node.get('text'):
                selector = {'text': node.get('text')}
            else:
                selector = {'description': node.get('content-desc')}
            if selector not in candidates:
                candidates.append(selector)
    if len(candidates) != 1:
        raise MobileError('POPUP_UNSUPPORTED', 'No unique ordinary popup close control', 'validation')
    return candidates[0]
