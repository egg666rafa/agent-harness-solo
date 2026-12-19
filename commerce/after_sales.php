<?php
// Run only through WP-CLI inside a disposable shop. No external gateway or email.
global $wpdb;
use Automattic\WooCommerce\Utilities\OrderUtil;
add_filter('pre_wp_mail','__return_true');
$r = json_decode(file_get_contents('php://stdin'), true, 32, JSON_THROW_ON_ERROR);
$op = $r['op'];
function lab_receipt($result) {
    echo 'AFTER_SALES:'.json_encode($result, JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES)."\n";
}
function lab_abort_at($hook, $n) {
    add_action($hook, function() use ($hook, $n) {
        static $number = 0;
        if (++$number === $n) {
            lab_receipt(['stopped'=>$hook, 'occurrence'=>$n]);
            exit;
        }
    }, 99, 0);
}
function lab_product($sku) {
    $p = wc_get_product(wc_get_product_id_by_sku($sku));
    if (!$p || $p->get_sku() !== $sku) { throw new RuntimeException('Missing product'); }
    return $p;
}
if ($op === 'configure') {
    update_option('woocommerce_custom_orders_table_data_sync_enabled','no');
    update_option('woocommerce_custom_orders_table_enabled', $r['storage']==='hpos'?'yes':'no');
    update_option('woocommerce_hold_stock_minutes',60);
    lab_receipt(['storage'=>get_option('woocommerce_custom_orders_table_enabled')]);
    return;
}
$storage = OrderUtil::custom_orders_table_usage_is_enabled() ? 'hpos' : 'cpt';
if ($storage !== $r['storage']) { throw new RuntimeException('Storage not selected'); }
if ($op === 'pending') {
    $order = wc_create_order(['created_via'=>'lab']);
    if (is_wp_error($order)) {throw new RuntimeException('Cannot create order');}
    $order->set_payment_method(new WC_Gateway_COD());
    foreach ($r['lines'] as $sku=>$amount) {
        if (!$order->add_product(lab_product($sku), $amount)) {throw new RuntimeException('Missing line');}
    }
    $order->calculate_totals();
    wc_reserve_stock_for_order($order);
    lab_receipt(['order'=>$order->get_id()]);
    return;
}
$id = $r['order'];
$order = wc_get_order($id);
if (!$order || $order->get_payment_method() !== 'cod') {throw new RuntimeException('Order not found');}
if ($op === 'observe') {
    $lines=[]; $products=[]; $notes=[]; $refunds=[];
    foreach($order->get_items() as $line_id=>$item) {
        $sku=$item->get_product()->get_sku();
        $lines[$sku]=['id'=>$line_id,'ordered'=>$item->get_quantity(),'total'=>$item->get_total(),
            'debit'=>$item->meta_exists('_reduced_stock') ? (int)$item->get_meta('_reduced_stock') : null,
            'returned'=>(int)$item->get_meta('_restock_refunded_items')];
    }
    foreach ($order->get_refunds() as $refund) {
        $items=[];
        foreach($refund->get_items() as $line) {
            $items[]=['line'=>(int)$line->get_meta('_refunded_item_id'),'sku'=>$line->get_product()->get_sku(),
                      'units'=>$line->get_quantity(), 'total'=>$line->get_total()];
        }
        $refunds[]=['id'=>$refund->get_id(),'amount'=>$refund->get_amount(),'paid'=>$refund->get_refunded_payment(),'lines'=>$items];
    }
    foreach (wc_get_order_notes(['order_id'=>$id,'orderby'=>'id','order'=>'ASC','limit'=>0]) as $note) {
        $notes[]=$note->content;
    }
    $n=(int)$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM {$wpdb->comments} WHERE comment_post_ID=%d AND comment_type='order_note' AND comment_approved='1'", $id));
    if ($wpdb->last_error || $n!==count($notes)) {throw new RuntimeException('Incomplete notes');}
    $raw=$wpdb->get_results($wpdb->prepare("SELECT product_id, stock_quantity FROM {$wpdb->prefix}wc_reserved_stock WHERE order_id=%d",$id),OBJECT_K);
    if ($wpdb->last_error) {throw new RuntimeException($wpdb->last_error);}
    if (isset($r['test']) && is_null(WC()->cart)) {wc_load_cart();}
    foreach($r['skus'] as $sku) {
        $p=lab_product($sku);
        $pid=$p->get_id();
        $data=['id'=>$pid,'qty'=>$p->get_stock_quantity(),'manage'=>$p->managing_stock(),'status'=>$p->get_stock_status(),
               'price'=>$p->get_price(),'held'=>(int)wc_get_held_stock_quantity($p),
               'reservation_row'=>isset($raw[$pid]) ? (int)$raw[$pid]->stock_quantity : 0];
        if (isset($r['test'])) {
            $data['cart']=[];
            foreach (array_unique([$r['test'][$sku],$r['test'][$sku]+1,$data['qty'],$data['qty']+1]) as $n) {
                WC()->cart->empty_cart();
                wc_clear_notices();
                $key=WC()->cart->add_to_cart($pid,$n);
                $line=$key?WC()->cart->get_cart_item($key):null;
                $data['cart'][]=['request'=>$n,'added'=>$key?(int)$line['quantity']:0,
                    'sku'=>$key?$line['data']->get_sku():null,'unit'=>$key?$line['data']->get_price():null];
            }
            WC()->cart->empty_cart();
            wc_clear_notices();
        }
        $products[$sku]=$data;
    }
    lab_receipt(['storage'=>$storage,'wc'=>WC_VERSION,'id'=>$id,'status'=>$order->get_status(),'total'=>$order->get_total(),
        'flag'=>(bool)$order->get_data_store()->get_stock_reduced($id),'lines'=>$lines,
        'refunds'=>$refunds,'notes'=>$notes,'products'=>$products]);
    return;
}
if ($op==='process') {
    if (isset($r['stop'])) {
        [$hook,$n] = $r['stop'];
        if (!in_array($hook,['woocommerce_product_set_stock','woocommerce_reduce_order_item_stock'],true)) {
            throw new RuntimeException('Unexpected hook');
        }
        lab_abort_at($hook,$n);
    }
    $result=(new WC_Gateway_COD())->process_payment($id);
    if ($result['result']!=='success') {throw new RuntimeException('COD transition failed');}
} elseif ($op==='cancel') {
    if (!empty($r['interrupt'])) {lab_abort_at('woocommerce_restore_order_item_stock',1);}
    if (!$order->update_status('cancelled')) {throw new RuntimeException('Cancellation failed');}
} elseif ($op==='refund') {
    $items=[];
    if ($r['units']) {
        foreach ($order->get_items() as $line_id=>$line) {
            if ($line->get_product()->get_sku()==='RAIL-A') {
                $items[$line_id]=['qty'=>$r['units'],'refund_total'=>$r['amount'],'refund_tax'=>[]];
            }
        }
        if (count($items)!==1) {throw new RuntimeException('Missing refund line');}
    }
    $refund=wc_create_refund(['order_id'=>$id, 'amount'=>$r['amount'],'line_items'=>$items,
        'restock_items'=>$r['restock'],'refund_payment'=>false]);
    if (is_wp_error($refund)) {throw new RuntimeException($refund->get_error_message());}
} elseif ($op==='hold') {
    if (!$order->update_status('on-hold')) {throw new RuntimeException('Cannot hold order');}
} elseif ($op==='save' || $op==='delete') {
    require_once WC_ABSPATH.'includes/admin/wc-admin-functions.php';
    $items=['order_item_id'=>[]];
    foreach ($order->get_items() as $line_id=>$item) {
        if ($item->get_product()->get_sku()!=='RAIL-A') {continue;}
        $items['order_item_id'][]=$line_id;
        $items['order_item_qty'][$line_id]=$op==='delete'?'0':(string)$item->get_quantity();
        $items['order_item_name'][$line_id]=$item->get_name();
        $items['order_item_tax_class'][$line_id]=$item->get_tax_class();
        $items['line_subtotal'][$line_id]=$item->get_subtotal();
        $items['line_total'][$line_id]=$item->get_total();
    }
    if (count($items['order_item_id'])!==1) {throw new RuntimeException('Wrong line count');}
    wc_save_order_items($id,$items);
} elseif ($op==='restore_lines') {
    wc_increase_stock_levels($id);
} elseif ($op==='restore_order') {
    wc_maybe_increase_stock_levels($id);
} else {throw new RuntimeException('Unknown order operation');}
lab_receipt(['finished'=>$op]);
