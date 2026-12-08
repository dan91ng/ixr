<?php // Rendered only for the requested authenticated user. ?>
                                        <div class="user-detail-panel">
                                            <div class="detail-head"><div><h3>编辑 <?=ua_h($user['display_name'])?></h3><div class="detail-meta">创建于 <?=ua_h($user['created_at'])?>；最后登录 <?=ua_h($user['last_login_at'] ?: '从未登录')?></div></div><span class="status <?=ua_h($user['status'])?>"><?=ua_h(ixr_status_label((string)$user['status']))?></span></div>
                                            <form method="post">
                                                <input type="hidden" name="csrf" value="<?=ua_h($csrf)?>">
                                                <input type="hidden" name="action" value="update">
                                                <input type="hidden" name="user_id" value="<?=ua_h($userId)?>">
                                                <div class="grid">
                                                    <div class="field"><label>显示名称</label><input name="display_name" value="<?=ua_h($user['display_name'])?>" maxlength="100"></div>
                                                    <div class="field"><label>新密码</label><input name="password" type="password" minlength="8" autocomplete="new-password" placeholder="留空则不修改"></div>
                                                    <div class="field"><label>流量额度（GB）</label><input name="traffic_limit_gb" type="number" min="0.01" step="0.01" value="<?=ua_h(ixr_limit_to_gb($limit))?>" placeholder="留空表示不限额"></div>
                                                    <div class="field"><label>到期时间</label><input name="expires_at" type="datetime-local" value="<?=ua_h(ixr_expiry_input($user['expires_at']))?>"></div>
                                                    <div class="field"><label>账户状态</label><label class="check"><input name="enabled" type="checkbox" value="1" <?=((int)$user['enabled'] === 1) ? 'checked' : ''?>> 启用用户</label></div>
                                                </div>
                                                <div class="ports-title top-space">IXR 共享端口</div>
                                                <div class="ports">
                                                    <?php foreach ($catalog as $port => $portConfig):
                                                        $ownerCount = $owners[$port] ?? 0;
                                                        $isOwn = isset($selectedPorts[$port]);
                                                        $otherOwnerCount = max(0, $ownerCount - ($isOwn ? 1 : 0));
                                                    ?>
                                                        <label class="port shared <?=$isOwn ? 'owned' : ''?>">
                                                            <input type="checkbox" name="ports[]" value="<?=ua_h($port)?>" <?=$isOwn ? 'checked' : ''?>>
                                                            <span><b><?=ua_h($portConfig['label'])?></b><small>端口 <?=ua_h($port)?><?=$isOwn ? ' · 当前用户已授权' : ' · 可共享'?><?=$otherOwnerCount > 0 ? ' · 另有 ' . ua_h($otherOwnerCount) . ' 个用户' : ''?></small></span>
                                                        </label>
                                                    <?php endforeach; ?>
                                                </div>
                                                <div class="ports-title top-space">IX 共享线路</div>
                                                <?php if (!$routeCatalog): ?>
                                                    <div class="empty">IX 线路目录暂时不可用，保存操作会保留现有线路授权。</div>
                                                <?php else: ?>
                                                    <div class="ports">
                                                        <?php foreach ($routeCatalog as $routeCode => $route): $isOwn = isset($selectedRoutes[$routeCode]); ?>
                                                            <label class="port shared <?=$isOwn ? 'owned' : ''?>">
                                                                <input type="checkbox" name="routes[]" value="<?=ua_h($routeCode)?>" <?=$isOwn ? 'checked' : ''?>>
                                                                <span><b><?=ua_h($route['display_name'])?></b><small><?=ua_h($route['address'])?>:<?=ua_h($route['port'])?><?=$isOwn ? ' · 当前用户' : ' · 可共享'?></small></span>
                                                            </label>
                                                        <?php endforeach; ?>
                                                    </div>
                                                <?php endif; ?>
                                                <button class="btn" type="submit">保存用户设置</button>
                                            </form>

                                            <div class="divider"></div>
                                            <div class="links">
                                                <div class="link-row"><b>VMess</b><input id="vmess-<?=ua_h($userId)?>" readonly value="<?=ua_h(ixr_subscription_url($user, 'v2ray'))?>"><button class="btn secondary" type="button" onclick="copyValue('vmess-<?=ua_h($userId)?>',this)">复制</button></div>
                                                <div class="link-row"><b>Surge</b><input id="surge-<?=ua_h($userId)?>" readonly value="<?=ua_h(ixr_subscription_url($user, 'surge'))?>"><button class="btn secondary" type="button" onclick="copyValue('surge-<?=ua_h($userId)?>',this)">复制</button></div>
                                            </div>
                                            <div class="actions">
                                                <form method="post" onsubmit="return confirm('确定清零该用户的累计流量？')"><input type="hidden" name="csrf" value="<?=ua_h($csrf)?>"><input type="hidden" name="action" value="reset_usage"><input type="hidden" name="user_id" value="<?=ua_h($userId)?>"><button class="btn secondary" type="submit">清零流量</button></form>
                                                <form method="post" onsubmit="return confirm('确定重置订阅 Token？旧链接会立即失效。')"><input type="hidden" name="csrf" value="<?=ua_h($csrf)?>"><input type="hidden" name="action" value="rotate_token"><input type="hidden" name="user_id" value="<?=ua_h($userId)?>"><button class="btn secondary" type="submit">重置订阅链接</button></form>
                                                <form method="post" onsubmit="return confirm('确定删除用户？删除前必须先解除全部 IXR 端口和 IX 线路授权。')"><input type="hidden" name="csrf" value="<?=ua_h($csrf)?>"><input type="hidden" name="action" value="delete"><input type="hidden" name="user_id" value="<?=ua_h($userId)?>"><button class="btn red" type="submit">删除用户</button></form>
                                            </div>
                                        </div>
