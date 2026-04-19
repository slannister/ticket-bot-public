"""tixcraft_parser.detect_login_required 的邊界測試。"""

from ticket_bot.platforms.tixcraft_parser import detect_login_required


def test_login_url_always_required():
    assert detect_login_required("", "https://tixcraft.com/login") is True
    assert detect_login_required("", "https://accounts.google.com/signin") is True
    assert detect_login_required("", "https://www.facebook.com/login.php") is True


def test_empty_html_on_non_login_url_not_required():
    assert detect_login_required("", "https://tixcraft.com/activity/game/demo") is False


def test_logged_out_nav_triggers_required():
    html = """
    <nav>
      <a href="/login">會員登入</a>
      <a href="/register">註冊</a>
    </nav>
    """
    assert detect_login_required(html, "https://tixcraft.com/") is True


def test_logged_in_page_with_hidden_login_modal_not_required():
    """tixcraft 已登入頁面常保留隱藏登入 modal / SEO nav，不應誤觸發。"""
    html = """
    <header>
      <a href="/user/profile">會員中心</a>
      <a href="/user/logout">登出</a>
    </header>
    <!-- 隱藏的登入 modal 仍在 DOM，不該被視為需要登入 -->
    <div id="loginModal" style="display:none">
      <a href="/login/google">Google 登入</a>
      <button>會員登入</button>
    </div>
    """
    assert detect_login_required(html, "https://tixcraft.com/activity/game/26_demo") is False


def test_logout_href_alone_enough_to_treat_as_logged_in():
    html = '<a href="/user/logout">Sign Out</a><a href="/login">會員登入</a>'
    assert detect_login_required(html, "https://tixcraft.com/") is False


def test_profile_href_with_login_entry_still_treated_as_not_logged_in():
    html = '<a href="/user/profile">會員中心</a><a href="/login">會員登入</a>'
    assert detect_login_required(html, "https://tixcraft.com/activity/game/26_demo") is True


def test_english_logout_text_also_recognized():
    html = """
    <a href="/account">Account</a>
    <a href="/signout">Sign Out</a>
    <a href="/login">Sign In</a>
    """
    assert detect_login_required(html, "https://tixcraft.com/") is False


def test_sign_in_text_with_route_without_href_is_required():
    html = """
    <button class="nav-sign-in">Sign In</button>
    <script>
      window.loginPath = "/login/google";
    </script>
    """
    assert detect_login_required(html, "https://tixcraft.com/activity/game/26_demo") is True


def test_sign_in_text_with_social_login_markers_is_required():
    html = """
    <div>Use your social network account to sign in!</div>
    <button>facebook</button>
    <button>google</button>
    <span>Sign In</span>
    """
    assert detect_login_required(html, "https://tixcraft.com/") is True
