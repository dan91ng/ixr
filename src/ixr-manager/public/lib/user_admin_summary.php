<?php // Shared by the paginated list and a saved-row response. ?>
                                <tr class="user-summary-row" id="user-<?=ua_h($userId)?>" data-user-detail="<?=ua_h($detailId)?>" tabindex="0">
                                    <td><div class="user-identity"><b><?=ua_h($user['display_name'])?></b><span>@<?=ua_h($user['username'])?></span></div></td>
                                    <td><span class="status <?=ua_h($user['status'])?>"><?=ua_h(ixr_status_label((string)$user['status']))?></span></td>
                                    <td class="quota-value"><?=ua_h(ixr_format_bytes($used))?></td>
                                    <td class="quota-value"><?=ua_h(ixr_format_bytes($limit))?></td>
                                    <td class="quota-value"><?=ua_h(ixr_format_bytes($remaining))?></td>
                                    <td class="expiry-value"><?=ua_h($user['expires_at'] ?: '长期有效')?></td>
                                    <td><div class="auth-counts"><span class="auth-count">IXR <?=ua_h(count($user['ports']))?></span><span class="auth-count">IX <?=ua_h(count($user['routes']))?></span></div></td>
                                    <td><button class="btn secondary compact" type="button" data-user-toggle="<?=ua_h($detailId)?>" aria-expanded="false" onclick="toggleUserDetail('<?=ua_h($detailId)?>')">编辑</button></td>
                                </tr>
