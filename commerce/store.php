<?php
// Called in WordPress by WP-CLI. Only the stock WooCommerce importer mutates products.
global $wpdb, $wp_version;
$req = json_decode(file_get_contents('php://stdin'), true, 64, JSON_THROW_ON_ERROR);
$reply = ['wp'=>$wp_version, 'wc'=>WC_VERSION, 'php'=>PHP_VERSION, 'db'=>$wpdb->get_var('SELECT VERSION()')];
if ($req['op'] === 'load') {
    require_once WC_ABSPATH.'includes/admin/importers/class-wc-product-csv-importer-controller.php';
    require_once WC_ABSPATH.'includes/import/class-wc-product-csv-importer.php';
    require_once WC_ABSPATH.'includes/admin/class-wc-admin-brands.php';
    if (isset($req['decimal'])) {
        update_option('woocommerce_price_decimal_sep', $req['decimal']);
        update_option('woocommerce_weight_unit', 'kg');
    }
    class PilotColumns extends WC_Product_CSV_Importer_Controller {
        public function mapping($raw) { return $this->auto_map_columns($raw, false); }
    }
    $file = wp_upload_bits('business.csv', null, $req['csv']);
    if ($file['error']) { throw new RuntimeException($file['error']); }
    $file = $file['file'];
    $options = ['delimiter'=>$req['delimiter'] ?? ',', 'enclosure'=>$req['enclosure'] ?? '"'];
    $controller = new PilotColumns();
    $keys = $controller::get_importer($file, $options)->get_raw_keys();
    $map = $controller->mapping($keys);
    if (isset($req['map'])) {
        $map = array_replace(array_fill_keys($keys, ''), $req['map']);
    }
    $reply['mapping'] = $map;
    $importer = $controller::get_importer($file, $options + [
        'mapping'=>$map,'update_existing'=>$req['update'],'parse'=>true,'prevent_timeouts'=>false,
    ]);
    $result = $importer->import();
    $reply['counts'] = array_map('count', $result);
    $reply['messages'] = [];
    foreach (['failed','skipped','warnings'] as $kind) {
        foreach (($result[$kind] ?? []) as $err) {
            $reply['messages'][] = [$kind, $err->get_error_code(), $err->get_error_message()];
        }
    }
    $reply['percent'] = $importer->get_percent_complete();
    unlink($file);
} elseif ($req['op'] === 'state') {
    $reply['products'] = [];
    $ids = $wpdb->get_col("SELECT ID FROM {$wpdb->posts} WHERE post_type IN ('product','product_variation') ORDER BY ID");
    foreach ($ids as $id) {
        $product = wc_get_product($id);
        if (!$product) { throw new RuntimeException('Unreadable product '.$id); }
        $attrs = [];
        foreach ($product->get_attributes() as $key=>$attr) {
            $attrs[$key] = is_object($attr) ? array_values($attr->get_options()) : $attr;
        }
        $reply['products'][] = [
            'id'=>(int)$id,'sku'=>$product->get_sku('edit'),'type'=>$product->get_type(),
            'parent'=>$product->get_parent_id(),'status'=>$product->get_status(),'name'=>$product->get_name('edit'),
            'regular'=>$product->get_regular_price('edit'),'sale'=>$product->get_sale_price('edit'),
            'price'=>$product->get_price('edit'),'qty'=>$product->get_stock_quantity('edit'),
            'stock'=>$product->get_stock_status('edit'),'manage'=>$product->get_manage_stock('edit'),
            'gtin'=>$product->get_global_unique_id('edit'),'attr'=>$attrs,
            'brands'=>wp_get_post_terms($id, 'product_brand', ['fields'=>'names']),
            'weight'=>$product->get_weight('edit'),
            'visibility'=>$product->get_catalog_visibility('edit'),'tax'=>$product->get_tax_status('edit'),
            'has_table'=>str_contains($product->get_description('edit'), '<table>'),
            'until'=>$product->get_date_on_sale_to('edit')?->date('Y-m-d H:i:s'),
        ];
    }
} elseif ($req['op'] === 'cart') {
    if (is_null(WC()->cart)) { wc_load_cart(); }
    $id = wc_get_product_id_by_sku($req['parent']);
    $prod = wc_get_product($id);
    $matched = $prod ? WC_Data_Store::load('product')->find_matching_product_variation($prod, $req['attributes']) : 0;
    $reply['match'] = $matched ? wc_get_product($matched)->get_sku() : null;
    WC()->cart->empty_cart();
    $key = $matched ? WC()->cart->add_to_cart($id, 1, $matched, $req['attributes']) : false;
    $reply['in_cart'] = (bool)$key;
    $reply['line_sku'] = $key ? WC()->cart->get_cart_item($key)['data']->get_sku() : null;
    $reply['unit'] = $key ? WC()->cart->get_cart_item($key)['data']->get_price() : null;
    WC()->cart->empty_cart();
} else {
    throw new RuntimeException('Bad shop operation');
}
echo 'LAB_JSON:'.json_encode($reply,JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES)."\n";
