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
