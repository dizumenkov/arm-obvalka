from app import create_app


def test_home_and_assets():
    app = create_app()
    app.config['TESTING'] = True
    with app.test_client() as client:
        page = client.get('/')
        assert page.status_code == 200
        assert '<h1>АРМ Обвалка</h1>' in page.get_data(as_text=True)
        assert 'id="fullscreenBtn"' in page.get_data(as_text=True)
        assert 'id="openArmSettings"' in page.get_data(as_text=True)
        assert 'id="armSettingsDialog"' in page.get_data(as_text=True)
        assert client.get('/static/js/settings.js').status_code == 200
        assert client.get('/static/css/settings.css').status_code == 200
        assert 'class="topbar"' not in page.get_data(as_text=True)
        assert '/static/css/workstation.css' in page.get_data(as_text=True)
        assert client.get('/static/css/workstation.css').status_code == 200
        assert '/static/css/arm.css' in page.get_data(as_text=True)
        assert '/static/js/arm.js' in page.get_data(as_text=True)
        assert client.get('/static/css/arm.css').status_code == 200
        assert client.get('/static/js/arm.js').status_code == 200


def test_health_reports_local_sqlite_mode():
    with create_app().test_client() as client:
        response = client.get('/api/health')
        assert response.status_code == 200
        assert response.json == {
            'status': 'ok',
            'mode': 'local_sqlite',
            'one_c_connected': False,
            'physical_scales_connected': False,
        }

def test_finished_product_buttons_have_centered_labels():
    """Names and today's weight share centered alignment in the product grid."""
    with create_app().test_client() as client:
        css = client.get('/static/css/arm.css').get_data(as_text=True)

    assert '.product-btn{' in css
    rule = css.split('.product-btn{', 1)[1].split('}', 1)[0]
    assert 'align-items:center' in rule
    assert 'text-align:center' in rule

def test_operator_screen_has_no_warehouse_or_cell_filters():
    with create_app().test_client() as client:
        page = client.get('/').get_data(as_text=True)
        js = client.get('/static/js/arm.js').get_data(as_text=True)

    for removed in ('id="openSettings"', 'id="stageFilter"',
                    'id="settingsDialog"', 'id="settingsSummary"',
                    'место хранения', 'Склады / ячейки'):
        assert removed not in page
    assert 'cellPairs' not in js
    assert 'stageFilter' not in js
    assert 'openSettings' not in js


def test_unselected_finished_product_buttons_have_separate_high_contrast_tiles():
    """Unselected buttons stay individually outlined; yellow active tile is unchanged."""
    import re

    with create_app().test_client() as client:
        css = client.get('/static/css/workstation.css').get_data(as_text=True)
        base_css = client.get('/static/css/arm.css').get_data(as_text=True)

    grids = re.findall(r'\.product-grid\s*\{([^}]*)\}', css)
    assert grids
    assert any(re.search(r'gap:\s*8px', grid) for grid in grids)

    normal = re.search(r'\.product-grid\s+\.product-btn:not\(\.active\)\s*\{([^}]*)\}', css)
    assert normal is not None
    assert re.search(r'border:\s*2px\s+solid\s+#[0-9a-f]{6}', normal.group(1))
    assert 'background:' in normal.group(1)
    assert 'box-shadow:' in normal.group(1)

    active = re.search(r'\.product-btn\.active\s*\{([^}]*)\}', base_css)
    assert active is not None and 'background:var(--yellow)' in active.group(1)

def test_input_headers_are_clickable_sort_controls_and_date_matches_party_font():
    with create_app().test_client() as client:
        html = client.get('/').get_data(as_text=True)
        css = client.get('/static/css/workstation.css').get_data(as_text=True)
        js = client.get('/static/js/arm.js').get_data(as_text=True)

    for name in ('materialSortName', 'materialSortBalance', 'partySortDate', 'partySortBalance'):
        assert f'id="{name}"' in html
        assert f'id="{name}Arrow"' in html
        assert f'id="{name}Header"' in html
    assert 'Партия / дата ↑' not in html
    assert 'aria-sort="ascending"' in html
    assert '.input-sort-btn {' in css
    assert '.party-table .party-main .party-date {' in css
    assert 'font-size:14px; font-weight:700' in css
    assert 'arm-obvalka.input-sort.v1' in js
    assert 'localStorage' in js
