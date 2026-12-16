# -*- coding: utf-8 -*-
"""蓝白工程风 UI 设计规则，供 HTTP、协议页和工具库共同使用。"""


FONT_UI = "Microsoft YaHei UI"
FONT_MONO = "Consolas"

COLOR_PRIMARY = "#0078D4"
COLOR_PRIMARY_HOVER = "#106EBE"
COLOR_PRIMARY_SOFT = "#EAF4FF"
COLOR_PRIMARY_BORDER = "#B8D9F5"
COLOR_VARIABLE = "#00A6A6"
COLOR_PAGE_BG = "#F4F7FA"
COLOR_SURFACE = "#FFFFFF"
COLOR_SURFACE_SUBTLE = "#F8FAFC"
COLOR_SURFACE_HOVER = "#F1F6FB"
COLOR_SURFACE_HEADER = "#E8EDF3"
COLOR_BORDER = "#D8E0E8"
COLOR_BORDER_STRONG = "#C6D0DA"
COLOR_DIVIDER = "#E9EEF3"
COLOR_TEXT = "#1F2937"
COLOR_TEXT_SECONDARY = "#5F6B7A"
COLOR_TEXT_MUTED = "#8A96A3"
COLOR_DANGER = "#C42B1C"
COLOR_DANGER_SOFT = "#FDF3F2"
COLOR_DANGER_BORDER = "#E8C5C0"
COLOR_SUCCESS = "#16803C"
COLOR_SUCCESS_HOVER = "#116A31"
COLOR_SUCCESS_SOFT = "#EAF7EF"
COLOR_SUCCESS_BORDER = "#A9D8BA"

RADIUS_SMALL = 4
RADIUS_CARD = 6

SPACE_XS = 4
SPACE_SM = 8
SPACE_MD = 12
SPACE_LG = 16

ICON_SIZE = 16
CONTROL_HEIGHT = 32
TAB_CONTROL_SIZE = 30
TABLE_ROW_HEIGHT = 38
DOCUMENT_TAB_WIDTH = 220

HTTP_METHOD_COLORS = {
    "GET": "#0B8F58",
    "POST": "#D48806",
    "PUT": "#0078D4",
    "PATCH": "#8B5CF6",
    "DELETE": "#C42B1C",
    "HEAD": "#0086A8",
    "OPTIONS": "#6B7280",
}

BROWSER_TAB_BAR_BG = "#DEE1E6"
BROWSER_TOOLBAR_BG = "#F8F9FA"
BROWSER_OMNIBOX_BG = "#F1F3F4"
BROWSER_OMNIBOX_BORDER = "#DADCE0"
BROWSER_BLUE = "#1A73E8"
BROWSER_TEXT = "#202124"
BROWSER_ICON = "#5F6368"


AGENT_BROWSER_STYLE = f"""
QMainWindow#agentBrowserWindow,
QWidget#agentBrowserRoot {{
    background-color: {BROWSER_TAB_BAR_BG};
}}
QWidget#browserTabStrip {{
    background-color: {BROWSER_TAB_BAR_BG};
    border-bottom: 1px solid #C8CCD1;
}}
QTabBar#browserTabs {{
    background: transparent;
    border: none;
    spacing: 2px;
}}
QTabBar#browserTabs::tab {{
    background-color: transparent;
    color: {BROWSER_TEXT};
    border: 1px solid transparent;
    border-bottom: none;
    border-top-left-radius: 9px;
    border-top-right-radius: 9px;
    min-width: 112px;
    max-width: 260px;
    min-height: 32px;
    max-height: 32px;
    padding: 0 30px 0 10px;
    margin: 0;
    font-family: "{FONT_UI}";
    font-size: 12px;
    font-weight: 500;
}}
QTabBar#browserTabs::tab:hover:!selected {{
    background-color: #D0D4D9;
}}
QTabBar#browserTabs::tab:selected {{
    background-color: {COLOR_SURFACE};
    border-color: #C8CCD1;
    color: {BROWSER_TEXT};
}}
QTabBar#browserTabs::tab:disabled {{
    color: #9AA0A6;
}}
QLabel#browserOmniboxIcon {{
    background: transparent;
    border: none;
}}
QWidget#browserToolbar {{
    background-color: {BROWSER_TOOLBAR_BG};
    border-bottom: 1px solid {BROWSER_OMNIBOX_BORDER};
}}
QToolButton#browserNavButton,
QToolButton#browserTabClose,
QToolButton#browserNewTab,
QToolButton#browserGoButton {{
    background: transparent;
    border: none;
    border-radius: 16px;
    padding: 0;
}}
QToolButton#browserNavButton {{
    min-width: 32px;
    max-width: 32px;
    min-height: 32px;
    max-height: 32px;
}}
QToolButton#browserTabClose {{
    min-width: 20px;
    max-width: 20px;
    min-height: 20px;
    max-height: 20px;
    border-radius: 10px;
}}
QToolButton#browserNewTab {{
    min-width: 28px;
    max-width: 28px;
    min-height: 28px;
    max-height: 28px;
    margin: 2px 0 2px 4px;
    border-radius: 14px;
}}
QToolButton#browserGoButton {{
    min-width: 30px;
    max-width: 30px;
    min-height: 30px;
    max-height: 30px;
    border-radius: 15px;
}}
QToolButton#browserNavButton:hover,
QToolButton#browserTabClose:hover,
QToolButton#browserNewTab:hover,
QToolButton#browserGoButton:hover {{
    background-color: #E8EAED;
}}
QToolButton#browserNavButton:pressed,
QToolButton#browserTabClose:pressed,
QToolButton#browserNewTab:pressed,
QToolButton#browserGoButton:pressed {{
    background-color: #DADCE0;
}}
QToolButton#browserNavButton:disabled,
QToolButton#browserGoButton:disabled {{
    background: transparent;
}}
QWidget#browserOmnibox {{
    background-color: {BROWSER_OMNIBOX_BG};
    border: 1px solid {BROWSER_OMNIBOX_BG};
    border-radius: 18px;
}}
QWidget#browserOmnibox:hover {{
    background-color: #E8EAED;
    border-color: #E8EAED;
}}
QWidget#browserOmnibox[focused="true"] {{
    background-color: {COLOR_SURFACE};
    border-color: {BROWSER_BLUE};
}}
QLineEdit#browserAddress {{
    background: transparent;
    color: {BROWSER_TEXT};
    border: none;
    border-radius: 0;
    padding: 0 4px;
    min-height: 32px;
    font-family: "{FONT_UI}";
    font-size: 14px;
    selection-background-color: #C7DCFA;
    selection-color: {BROWSER_TEXT};
}}
QLineEdit#browserAddress:focus {{
    border: none;
}}
QWebEngineView#browserView {{
    background-color: {COLOR_SURFACE};
    border: none;
}}
QProgressBar#browserProgress {{
    background-color: #E8EAED;
    border: none;
    min-height: 2px;
    max-height: 2px;
}}
QProgressBar#browserProgress::chunk {{
    background-color: {BROWSER_BLUE};
}}
QLabel#browserStatus {{
    background-color: {BROWSER_TOOLBAR_BG};
    color: {BROWSER_ICON};
    border-top: 1px solid #E8EAED;
    padding: 3px 9px;
    font-family: "{FONT_UI}";
    font-size: 11px;
}}
QDialog#browserDownloadsDialog,
QWidget#browserDownloadsContent {{
    background-color: {COLOR_SURFACE};
    color: {BROWSER_TEXT};
}}
QLabel#browserDownloadsTitle {{
    color: {BROWSER_TEXT};
    font-family: "{FONT_UI}";
    font-size: 18px;
    font-weight: 600;
}}
QScrollArea#browserDownloadsScroll {{
    background-color: {COLOR_SURFACE};
    border: none;
}}
QFrame#browserDownloadRow {{
    background-color: #F8F9FA;
    border: 1px solid #E8EAED;
    border-radius: 8px;
}}
QLabel#browserDownloadsEmpty {{
    color: {BROWSER_ICON};
    font-family: "{FONT_UI}";
    font-size: 13px;
    padding: 32px 8px;
}}
QLabel#browserDownloadName {{
    color: {BROWSER_TEXT};
    font-family: "{FONT_UI}";
    font-size: 13px;
    font-weight: 600;
}}
QLabel#browserDownloadStatus {{
    color: {BROWSER_BLUE};
    font-family: "{FONT_UI}";
    font-size: 12px;
}}
QLabel#browserDownloadError {{
    color: #B42318;
    font-family: "{FONT_UI}";
    font-size: 12px;
}}
QLabel#browserDownloadMeta {{
    color: #5F6368;
    font-family: "{FONT_UI}";
    font-size: 11px;
}}
QPushButton#browserDownloadPrimary {{
    background-color: {BROWSER_BLUE};
    color: white;
    border: none;
    border-radius: 14px;
    min-height: 28px;
    padding: 0 12px;
    font-family: "{FONT_UI}";
    font-size: 12px;
}}
QPushButton#browserDownloadPrimary:hover {{
    background-color: #1765CC;
}}
QPushButton#browserDownloadPrimary:disabled {{
    background-color: #E8EAED;
    color: #9AA0A6;
}}
QPushButton#browserDownloadAction {{
    background-color: transparent;
    color: {BROWSER_BLUE};
    border: 1px solid #DADCE0;
    border-radius: 14px;
    min-height: 28px;
    padding: 0 10px;
    font-family: "{FONT_UI}";
    font-size: 12px;
}}
QPushButton#browserDownloadAction:hover {{
    background-color: #E8F0FE;
    border-color: #D2E3FC;
}}
"""


HTTP_TABLE_STYLE = f"""
QTableWidget {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    gridline-color: {COLOR_DIVIDER};
    selection-background-color: {COLOR_PRIMARY_SOFT};
    selection-color: {COLOR_TEXT};
    font-family: "{FONT_UI}";
    font-size: 13px;
    outline: 0;
}}
QTableWidget::item {{
    padding: 5px 8px;
    border: none;
    border-bottom: 1px solid {COLOR_DIVIDER};
}}
QTableWidget::item:hover {{
    background-color: {COLOR_SURFACE_SUBTLE};
}}
QTableWidget::item:selected {{
    background-color: {COLOR_PRIMARY_SOFT};
    color: {COLOR_TEXT};
}}
QHeaderView::section {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT_SECONDARY};
    border: none;
    border-right: 1px solid {COLOR_DIVIDER};
    border-bottom: 1px solid {COLOR_BORDER};
    padding: 5px 8px;
    font-family: "{FONT_UI}";
    font-size: 12px;
    font-weight: 600;
}}
QHeaderView::section:hover {{
    background-color: {COLOR_SURFACE_HOVER};
    color: {COLOR_TEXT};
}}
"""


HTTP_CODE_EDITOR_STYLE = f"""
QPlainTextEdit {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    padding: 8px;
    selection-background-color: #C9E4FA;
    font-family: "{FONT_MONO}";
    font-size: 13px;
}}
QPlainTextEdit:hover {{
    border-color: {COLOR_BORDER_STRONG};
}}
QPlainTextEdit:focus {{
    border-color: {COLOR_PRIMARY};
}}
QPlainTextEdit:disabled {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT_MUTED};
    border-color: {COLOR_DIVIDER};
}}
"""


HTTP_PAGE_STYLE = f"""
QWidget#httpPage {{
    background-color: {COLOR_PAGE_BG};
}}
QWidget#httpPage QLabel {{
    color: {COLOR_TEXT_SECONDARY};
    font-size: 13px;
}}
QLabel#httpSectionTitle {{
    color: {COLOR_TEXT};
    font-size: 14px;
    font-weight: 600;
}}
QLabel#httpHint {{
    color: {COLOR_TEXT_MUTED};
    font-size: 12px;
}}
QWidget#httpTabSurface,
QWidget#httpRequestPanel,
QWidget#httpResponsePanel {{
    background-color: {COLOR_SURFACE};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_CARD}px;
}}
QToolButton[httpTabControl="true"] {{
    background-color: transparent;
    border: none;
    border-radius: {RADIUS_SMALL}px;
    color: {COLOR_TEXT_SECONDARY};
    padding: 0;
}}
QToolButton[httpTabControl="true"]:hover {{
    background-color: {COLOR_SURFACE_HOVER};
    color: {COLOR_TEXT};
}}
QToolButton[httpTabControl="true"]:pressed {{
    background-color: {COLOR_PRIMARY_SOFT};
}}
QToolButton[httpTabControl="true"]:disabled {{
    background-color: transparent;
    color: #C4CDD6;
}}
QToolButton#httpNewDocument {{
    background-color: transparent;
    border: none;
    border-radius: {RADIUS_SMALL}px;
    padding: 0;
}}
QToolButton#httpNewDocument:hover {{
    background-color: {COLOR_SURFACE_HOVER};
}}
QToolButton#httpEnvironmentButton {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    padding: 0 24px 0 9px;
    font-size: 12px;
}}
QToolButton#httpEnvironmentButton:hover {{
    background-color: {COLOR_SURFACE_HOVER};
    border-color: {COLOR_PRIMARY_BORDER};
    color: {COLOR_PRIMARY};
}}
QTabBar#httpDocuments {{
    background-color: transparent;
}}
QTabBar#httpDocuments::tab {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT_SECONDARY};
    border: 1px solid transparent;
    border-radius: {RADIUS_SMALL}px;
    padding: 5px 12px;
    margin-right: 3px;
    font-size: 12px;
}}
QTabBar#httpDocuments::tab:hover {{
    background-color: {COLOR_SURFACE_HOVER};
    color: {COLOR_TEXT};
}}
QTabBar#httpDocuments::tab:selected {{
    background-color: {COLOR_PRIMARY_SOFT};
    color: {COLOR_TEXT};
    border-color: {COLOR_PRIMARY_BORDER};
    font-weight: 600;
}}
QLineEdit,
QSpinBox,
QComboBox {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    padding: 4px 9px;
    min-height: 22px;
    font-family: "{FONT_UI}";
    font-size: 13px;
    font-weight: 400;
}}
QComboBox QAbstractItemView {{
    font-family: "{FONT_UI}";
    font-size: 13px;
    font-weight: 400;
}}
QComboBox QAbstractItemView::item {{
    padding: 6px 10px;
    min-height: 28px;
    font-family: "{FONT_UI}";
    font-size: 13px;
    font-weight: 400;
}}
QComboBox QAbstractItemView::item:selected {{
    font-weight: 400;
}}
QWidget#httpUrlShell {{
    background-color: {COLOR_SURFACE};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
}}
QWidget#httpUrlShell:hover {{
    border-color: {COLOR_PRIMARY_BORDER};
}}
QWidget#httpUrlShell[focused="true"] {{
    border-color: {COLOR_PRIMARY};
}}
QWidget#httpUrlShell QPlainTextEdit#httpUrlEditor {{
    background-color: transparent;
    border: none;
    border-radius: 0;
    padding: 5px 9px;
}}
QWidget#httpUrlShell QComboBox#httpVersionCombo {{
    background-color: transparent;
    border: none;
    border-left: 1px solid {COLOR_DIVIDER};
    border-radius: 0;
    padding: 0 8px;
    min-height: 30px;
    color: {COLOR_TEXT_SECONDARY};
}}
QWidget#httpUrlShell QComboBox#httpVersionCombo:hover,
QWidget#httpUrlShell QComboBox#httpVersionCombo:focus {{
    background-color: {COLOR_SURFACE_HOVER};
    color: {COLOR_TEXT};
}}
QPlainTextEdit#httpUrlEditor {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    padding: 5px 9px;
    selection-background-color: #C9E4FA;
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QPlainTextEdit#httpUrlEditor:hover {{
    border-color: {COLOR_PRIMARY_BORDER};
}}
QPlainTextEdit#httpUrlEditor:focus {{
    border-color: {COLOR_PRIMARY};
}}
QLineEdit:hover,
QSpinBox:hover,
QComboBox:hover,
QLineEdit:focus,
QSpinBox:focus,
QComboBox:focus {{
    border-color: {COLOR_PRIMARY_BORDER};
}}
QLineEdit:focus,
QSpinBox:focus,
QComboBox:focus {{
    border-color: {COLOR_PRIMARY};
}}
QLineEdit:disabled,
QSpinBox:disabled,
QComboBox:disabled {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT_MUTED};
    border-color: {COLOR_DIVIDER};
}}
QPushButton {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    padding: 4px 12px;
    min-height: 22px;
    font-size: 13px;
    font-weight: 500;
}}
QPushButton:hover {{
    background-color: {COLOR_SURFACE_HOVER};
    border-color: {COLOR_PRIMARY_BORDER};
    color: {COLOR_PRIMARY};
}}
QPushButton:pressed {{
    background-color: {COLOR_PRIMARY_SOFT};
}}
QPushButton:disabled {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT_MUTED};
    border-color: {COLOR_DIVIDER};
}}
QPushButton#httpSend {{
    background-color: {COLOR_PRIMARY};
    color: #FFFFFF;
    border-color: {COLOR_PRIMARY};
    padding: 4px 18px;
    font-weight: 600;
}}
QPushButton#httpSend:hover {{
    background-color: {COLOR_PRIMARY_HOVER};
    border-color: {COLOR_PRIMARY_HOVER};
    color: #FFFFFF;
}}
QPushButton#httpSend:disabled {{
    background-color: #B7C9DB;
    border-color: #B7C9DB;
    color: #FFFFFF;
}}
QToolButton#httpRowDelete {{
    background-color: transparent;
    border: none;
    border-radius: {RADIUS_SMALL}px;
    padding: 0;
}}
QToolButton#httpRowDelete:hover {{
    background-color: {COLOR_DANGER_SOFT};
}}
QWidget#httpRowActionHost {{
    background-color: transparent;
}}
QTabWidget#httpRequestTabs::pane,
QTabWidget#httpResponseTabs::pane,
QTabWidget#httpActualTabs::pane {{
    background-color: {COLOR_SURFACE};
    border: none;
    border-top: 1px solid {COLOR_DIVIDER};
}}
QTabWidget#httpRequestTabs QTabBar::tab,
QTabWidget#httpResponseTabs QTabBar::tab,
QTabWidget#httpActualTabs QTabBar::tab {{
    background-color: transparent;
    color: {COLOR_TEXT_SECONDARY};
    border: none;
    border-bottom: 2px solid transparent;
    padding: 7px 13px;
    font-size: 13px;
}}
QTabWidget#httpRequestTabs QTabBar::tab:hover,
QTabWidget#httpResponseTabs QTabBar::tab:hover,
QTabWidget#httpActualTabs QTabBar::tab:hover {{
    background-color: {COLOR_SURFACE_HOVER};
    color: {COLOR_TEXT};
}}
QTabWidget#httpRequestTabs QTabBar::tab:selected,
QTabWidget#httpResponseTabs QTabBar::tab:selected,
QTabWidget#httpActualTabs QTabBar::tab:selected {{
    color: {COLOR_PRIMARY};
    border-bottom-color: {COLOR_PRIMARY};
    font-weight: 400;
}}
QRadioButton {{
    color: {COLOR_TEXT_SECONDARY};
    spacing: 5px;
    font-size: 13px;
}}
QRadioButton:hover {{
    color: {COLOR_TEXT};
}}
QCheckBox {{
    color: {COLOR_TEXT_SECONDARY};
    spacing: 6px;
    font-size: 13px;
}}
QCheckBox:hover {{
    color: {COLOR_TEXT};
}}
{HTTP_CODE_EDITOR_STYLE}
QSplitter#httpWorkspace::handle {{
    background-color: {COLOR_PAGE_BG};
    height: 8px;
}}
"""


HTTP_ENVIRONMENT_DIALOG_STYLE = f"""
QDialog#httpEnvironmentDialog {{
    background-color: {COLOR_PAGE_BG};
}}
QDialog#httpEnvironmentDialog QLabel {{
    color: {COLOR_TEXT_SECONDARY};
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QDialog#httpEnvironmentDialog QLabel#httpDialogTitle {{
    color: {COLOR_TEXT};
    font-size: 14px;
    font-weight: 600;
}}
QDialog#httpEnvironmentDialog QLabel#httpEnvironmentHint {{
    color: {COLOR_TEXT_MUTED};
    font-size: 12px;
}}
QWidget#httpEnvironmentPanel {{
    background-color: {COLOR_SURFACE};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_CARD}px;
}}
QListWidget#httpEnvironmentList {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    padding: 4px;
    outline: 0;
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QListWidget#httpEnvironmentList::item {{
    min-height: 30px;
    padding: 3px 9px;
    margin: 2px;
    border-radius: {RADIUS_SMALL}px;
}}
QListWidget#httpEnvironmentList::item:hover {{
    background-color: {COLOR_SURFACE_HOVER};
    color: {COLOR_TEXT};
}}
QListWidget#httpEnvironmentList::item:selected {{
    background-color: {COLOR_PRIMARY_SOFT};
    color: #0067B8;
}}
QDialog#httpEnvironmentDialog QLineEdit {{
    min-height: 24px;
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QDialog#httpEnvironmentDialog QPushButton {{
    min-height: 28px;
    padding: 3px 12px;
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QDialog#httpEnvironmentDialog QPushButton:hover {{
    background-color: {COLOR_SURFACE_HOVER};
    border-color: {COLOR_PRIMARY_BORDER};
    color: {COLOR_PRIMARY};
}}
QDialog#httpEnvironmentDialog QPushButton#httpEnvironmentPrimary {{
    background-color: {COLOR_PRIMARY};
    border-color: {COLOR_PRIMARY};
    color: #FFFFFF;
    font-weight: 600;
}}
QDialog#httpEnvironmentDialog QPushButton#httpEnvironmentPrimary:hover {{
    background-color: {COLOR_PRIMARY_HOVER};
    border-color: {COLOR_PRIMARY_HOVER};
    color: #FFFFFF;
}}
"""


TOOL_PAGE_STYLE = f"""
QWidget#toolPage {{
    background-color: {COLOR_PAGE_BG};
}}
QWidget#toolPage QLabel {{
    background: transparent;
    color: {COLOR_TEXT_SECONDARY};
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QLabel#toolPageTitle {{
    color: {COLOR_TEXT};
    font-size: 20px;
    font-weight: 600;
}}
QLabel#toolPageSubtitle {{
    color: {COLOR_TEXT_MUTED};
    font-size: 12px;
}}
QLabel#toolCardTitle {{
    color: {COLOR_TEXT};
    font-size: 14px;
    font-weight: 600;
}}
QLabel#toolCardSubtitle,
QLabel#toolHint {{
    color: {COLOR_TEXT_MUTED};
    font-size: 12px;
}}
QLabel#toolFieldLabel {{
    color: {COLOR_TEXT_SECONDARY};
    font-size: 12px;
}}
QLabel[toolBadge="true"] {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT_SECONDARY};
    border: 1px solid {COLOR_DIVIDER};
    border-radius: 9px;
    padding: 1px 9px;
    font-size: 12px;
}}
QLabel[toolBadge="true"][tone="primary"] {{
    background-color: {COLOR_PRIMARY_SOFT};
    color: #0067B8;
    border-color: {COLOR_PRIMARY_BORDER};
}}
QLabel[toolBadge="true"][tone="success"] {{
    background-color: #EFFAF2;
    color: #107C10;
    border-color: #C9E8D1;
}}
QLabel[toolBadge="true"][tone="error"] {{
    background-color: {COLOR_DANGER_SOFT};
    color: {COLOR_DANGER};
    border-color: {COLOR_DANGER_BORDER};
}}
QLabel[toolTone="error"] {{
    color: {COLOR_DANGER};
    font-size: 12px;
}}
QLabel[toolTone="success"] {{
    color: #107C10;
    font-size: 12px;
}}
QFrame#toolAccent {{
    background-color: {COLOR_PRIMARY};
    border: none;
    border-radius: 2px;
}}
QFrame#toolCard {{
    background-color: {COLOR_SURFACE};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_CARD}px;
}}
QFrame#toolMetric {{
    background-color: {COLOR_SURFACE_SUBTLE};
    border: 1px solid {COLOR_DIVIDER};
    border-radius: {RADIUS_SMALL}px;
}}
QFrame#toolDivider {{
    background-color: {COLOR_DIVIDER};
    border: none;
    max-height: 1px;
}}
QFrame#qrCell {{
    background-color: {COLOR_SURFACE};
    border: 1px solid {COLOR_DIVIDER};
    border-radius: {RADIUS_SMALL}px;
}}
QFrame#qrCell:hover {{
    background-color: {COLOR_SURFACE_SUBTLE};
    border-color: {COLOR_PRIMARY_BORDER};
}}
QLabel#qrText {{
    color: {COLOR_TEXT};
    font-size: 13px;
    font-weight: 600;
}}
QWidget#toolPage QLabel#qrPreviewText {{
    color: {COLOR_TEXT};
    font-size: 16px;
    font-weight: 600;
    padding: 2px 0;
}}
QLabel#qrError {{
    color: {COLOR_DANGER};
    font-size: 12px;
}}
QFrame#qrPreviewOverlay {{
    background-color: rgba(15, 23, 42, 150);
    border: none;
}}
QFrame#qrEnlargedCard {{
    background-color: {COLOR_SURFACE};
    border: 1px solid {COLOR_BORDER_STRONG};
    border-radius: {RADIUS_CARD}px;
}}
QPushButton#qrPreviewClose {{
    background-color: transparent;
    color: {COLOR_TEXT_SECONDARY};
    border: none;
    border-radius: {RADIUS_SMALL}px;
    padding: 0;
    font-size: 22px;
    font-weight: 400;
}}
QPushButton#qrPreviewClose:hover {{
    background-color: {COLOR_DANGER_SOFT};
    color: {COLOR_DANGER};
    border: none;
}}
QWidget#toolPage QLineEdit,
QWidget#toolPage QSpinBox,
QWidget#toolPage QComboBox {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    padding: 4px 9px;
    min-height: 22px;
    font-family: "{FONT_UI}";
    font-size: 13px;
    font-weight: 400;
}}
QWidget#toolPage QLineEdit:hover,
QWidget#toolPage QSpinBox:hover,
QWidget#toolPage QComboBox:hover {{
    border-color: {COLOR_PRIMARY_BORDER};
}}
QWidget#toolPage QLineEdit:focus,
QWidget#toolPage QSpinBox:focus,
QWidget#toolPage QComboBox:focus {{
    border-color: {COLOR_PRIMARY};
}}
QWidget#toolPage QLineEdit[toolResult="true"] {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT};
    border-color: {COLOR_DIVIDER};
}}
QWidget#toolPage QLineEdit[toolAccentResult="true"] {{
    background-color: {COLOR_PRIMARY_SOFT};
    color: #005A9E;
    border-color: {COLOR_PRIMARY_BORDER};
    font-weight: 600;
}}
QWidget#toolPage QPlainTextEdit,
QWidget#toolPage QTextEdit {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    padding: 7px 8px;
    selection-background-color: #C9E4FA;
    font-family: "{FONT_MONO}";
    font-size: 13px;
}}
QWidget#toolPage QPlainTextEdit:hover,
QWidget#toolPage QTextEdit:hover {{
    border-color: {COLOR_PRIMARY_BORDER};
}}
QWidget#toolPage QPlainTextEdit:focus,
QWidget#toolPage QTextEdit:focus {{
    border-color: {COLOR_PRIMARY};
}}
QWidget#toolPage QPlainTextEdit[toolReadonly="true"],
QWidget#toolPage QTextEdit[toolReadonly="true"] {{
    background-color: {COLOR_SURFACE_SUBTLE};
}}
QWidget#toolPage QPushButton {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    padding: 4px 13px;
    min-height: 22px;
    font-family: "{FONT_UI}";
    font-size: 13px;
    font-weight: 500;
}}
QWidget#toolPage QPushButton:hover {{
    background-color: {COLOR_SURFACE_HOVER};
    border-color: {COLOR_PRIMARY_BORDER};
    color: {COLOR_PRIMARY};
}}
QWidget#toolPage QPushButton:pressed {{
    background-color: {COLOR_PRIMARY_SOFT};
}}
QWidget#toolPage QPushButton:disabled {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT_MUTED};
    border-color: {COLOR_DIVIDER};
}}
QWidget#toolPage QPushButton[toolPrimary="true"] {{
    background-color: {COLOR_PRIMARY};
    color: #FFFFFF;
    border-color: {COLOR_PRIMARY};
}}
QWidget#toolPage QPushButton[toolPrimary="true"]:hover {{
    background-color: {COLOR_PRIMARY_HOVER};
    color: #FFFFFF;
    border-color: {COLOR_PRIMARY_HOVER};
}}
QWidget#toolPage QPushButton[toolPrimary="true"]:disabled {{
    background-color: #B7C9DB;
    color: #FFFFFF;
    border-color: #B7C9DB;
}}
QWidget#toolPage QPushButton[toolSegment="true"]:checked {{
    background-color: {COLOR_PRIMARY_SOFT};
    color: #0067B8;
    border-color: {COLOR_PRIMARY_BORDER};
}}
QWidget#toolPage QCheckBox {{
    color: {COLOR_TEXT_SECONDARY};
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QWidget#toolPage QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollBar#qrPreviewScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 0;
    border: none;
}}
QScrollBar#qrPreviewScrollBar::handle:vertical {{
    background-color: {COLOR_BORDER_STRONG};
    min-height: 30px;
    border-radius: 4px;
}}
QScrollBar#qrPreviewScrollBar::handle:vertical:hover {{
    background-color: {COLOR_TEXT_MUTED};
}}
QScrollBar#qrPreviewScrollBar::handle:vertical:disabled {{
    background: transparent;
}}
QScrollBar#qrPreviewScrollBar::add-line:vertical,
QScrollBar#qrPreviewScrollBar::sub-line:vertical,
QScrollBar#qrPreviewScrollBar::add-page:vertical,
QScrollBar#qrPreviewScrollBar::sub-page:vertical {{
    background: transparent;
    border: none;
    height: 0;
}}
QWidget#toolPage QSplitter::handle {{
    background-color: {COLOR_PAGE_BG};
}}
QSplitter#toolSplit::handle:horizontal {{
    width: 8px;
}}
QSplitter#toolSplit::handle:vertical {{
    height: 8px;
}}
QTabWidget#toolTabs::pane {{
    background-color: {COLOR_SURFACE};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_CARD}px;
    top: -1px;
}}
QTabWidget#toolTabs QTabBar::tab {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT_SECONDARY};
    border: 1px solid {COLOR_BORDER};
    border-bottom: none;
    border-top-left-radius: {RADIUS_SMALL}px;
    border-top-right-radius: {RADIUS_SMALL}px;
    padding: 7px 16px;
    margin-right: 4px;
    font-size: 13px;
}}
QTabWidget#toolTabs QTabBar::tab:hover {{
    background-color: {COLOR_SURFACE_HOVER};
    color: {COLOR_TEXT};
}}
QTabWidget#toolTabs QTabBar::tab:selected {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_PRIMARY};
    border-color: {COLOR_BORDER};
}}
QWidget#toolTabPage {{
    background-color: {COLOR_SURFACE};
}}
"""


PROTOCOL_WORKSPACE_STYLE = f"""
QWidget#mqttPage,
QWidget#websocketPage {{
    background-color: {COLOR_PAGE_BG};
}}
QTabWidget#mqttModeTabs::pane {{
    background-color: {COLOR_PAGE_BG};
    border: none;
    top: -1px;
}}
QTabWidget#mqttModeTabs QTabBar::tab {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT_SECONDARY};
    border: 1px solid {COLOR_BORDER};
    border-bottom: none;
    padding: 7px 18px;
    margin-right: 4px;
    border-top-left-radius: {RADIUS_SMALL}px;
    border-top-right-radius: {RADIUS_SMALL}px;
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QTabWidget#mqttModeTabs QTabBar::tab:hover {{
    background-color: {COLOR_SURFACE_HOVER};
    color: {COLOR_TEXT};
}}
QTabWidget#mqttModeTabs QTabBar::tab:selected {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_PRIMARY};
    border-color: {COLOR_BORDER};
}}
QWidget#protocolCard {{
    background-color: {COLOR_SURFACE};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_CARD}px;
}}
QWidget#mqttPage QLabel,
QWidget#websocketPage QLabel {{
    color: {COLOR_TEXT_SECONDARY};
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QLabel#protocolSectionTitle {{
    color: {COLOR_TEXT};
    font-size: 14px;
    font-weight: 600;
}}
QLabel#protocolHint {{
    color: {COLOR_TEXT_MUTED};
    font-size: 12px;
}}
QWidget#mqttPage QLineEdit,
QWidget#mqttPage QSpinBox,
QWidget#mqttPage QComboBox,
QWidget#websocketPage QLineEdit,
QWidget#websocketPage QSpinBox,
QWidget#websocketPage QComboBox {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    padding: 4px 8px;
    min-height: 22px;
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QWidget#mqttPage QLineEdit:hover,
QWidget#mqttPage QSpinBox:hover,
QWidget#mqttPage QComboBox:hover,
QWidget#websocketPage QLineEdit:hover,
QWidget#websocketPage QSpinBox:hover,
QWidget#websocketPage QComboBox:hover {{
    border-color: {COLOR_PRIMARY_BORDER};
}}
QWidget#mqttPage QLineEdit:focus,
QWidget#mqttPage QSpinBox:focus,
QWidget#mqttPage QComboBox:focus,
QWidget#websocketPage QLineEdit:focus,
QWidget#websocketPage QSpinBox:focus,
QWidget#websocketPage QComboBox:focus {{
    border-color: {COLOR_PRIMARY};
}}
QWidget#mqttPage QPushButton,
QWidget#websocketPage QPushButton {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    padding: 4px 12px;
    min-height: 22px;
    font-family: "{FONT_UI}";
    font-size: 13px;
    font-weight: 500;
}}
QWidget#mqttPage QPushButton:hover,
QWidget#websocketPage QPushButton:hover {{
    background-color: {COLOR_SURFACE_HOVER};
    border-color: {COLOR_PRIMARY_BORDER};
    color: {COLOR_PRIMARY};
}}
QWidget#mqttPage QPushButton:disabled,
QWidget#websocketPage QPushButton:disabled {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT_MUTED};
    border-color: {COLOR_DIVIDER};
}}
QWidget#mqttPage QPushButton[protocolPrimary="true"],
QWidget#websocketPage QPushButton[protocolPrimary="true"] {{
    background-color: {COLOR_PRIMARY};
    color: #FFFFFF;
    border-color: {COLOR_PRIMARY};
    font-weight: 600;
}}
QWidget#mqttPage QPushButton[protocolPrimary="true"]:hover,
QWidget#websocketPage QPushButton[protocolPrimary="true"]:hover {{
    background-color: {COLOR_PRIMARY_HOVER};
    border-color: {COLOR_PRIMARY_HOVER};
    color: #FFFFFF;
}}
QWidget#websocketPage QPushButton[protocolPrimary="true"][connected="true"] {{
    background-color: {COLOR_DANGER};
    border-color: {COLOR_DANGER};
    color: #FFFFFF;
}}
QWidget#websocketPage QPushButton[protocolPrimary="true"][connected="true"]:hover {{
    background-color: #A4262C;
    border-color: #A4262C;
}}
QWidget#mqttPage QCheckBox,
QWidget#websocketPage QCheckBox {{
    color: {COLOR_TEXT_SECONDARY};
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QWidget#mqttPage QPlainTextEdit,
QWidget#websocketPage QPlainTextEdit {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    padding: 8px;
    selection-background-color: #C9E4FA;
    font-family: "{FONT_MONO}";
    font-size: 13px;
}}
QWidget#mqttPage QPlainTextEdit:focus,
QWidget#websocketPage QPlainTextEdit:focus {{
    border-color: {COLOR_PRIMARY};
}}
QGroupBox#protocolGroupCard {{
    background-color: {COLOR_SURFACE};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_CARD}px;
    margin-top: 22px;
    padding: 12px 10px 10px 10px;
    font-family: "{FONT_UI}";
    font-size: 13px;
    font-weight: 600;
    color: {COLOR_TEXT};
}}
QGroupBox#protocolGroupCard::title {{
    subcontrol-origin: margin;
    left: 10px;
    top: 4px;
    padding: 4px 6px;
    color: {COLOR_TEXT};
    background-color: {COLOR_SURFACE};
    font-size: 13px;
}}
QSplitter#protocolSplit::handle {{
    background-color: {COLOR_PAGE_BG};
    width: 8px;
}}
"""


PROTOCOL_SETTINGS_STYLE = f"""
QWidget#mqttSettingsPage,
QWidget#mqttServerSettingsPage,
QWidget#websocketSettingsPage {{
    background-color: {COLOR_SURFACE};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_CARD}px;
}}
QWidget#mqttSettingsPage QLabel,
QWidget#mqttServerSettingsPage QLabel,
QWidget#websocketSettingsPage QLabel {{
    color: {COLOR_TEXT_SECONDARY};
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QWidget#mqttSettingsPage QLineEdit,
QWidget#mqttSettingsPage QSpinBox,
QWidget#mqttSettingsPage QComboBox,
QWidget#mqttServerSettingsPage QLineEdit,
QWidget#mqttServerSettingsPage QSpinBox,
QWidget#mqttServerSettingsPage QComboBox,
QWidget#websocketSettingsPage QLineEdit,
QWidget#websocketSettingsPage QSpinBox {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    min-height: 24px;
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QWidget#mqttSettingsPage QLineEdit:focus,
QWidget#mqttSettingsPage QSpinBox:focus,
QWidget#mqttSettingsPage QComboBox:focus,
QWidget#mqttServerSettingsPage QLineEdit:focus,
QWidget#mqttServerSettingsPage QSpinBox:focus,
QWidget#mqttServerSettingsPage QComboBox:focus,
QWidget#websocketSettingsPage QLineEdit:focus,
QWidget#websocketSettingsPage QSpinBox:focus {{
    border-color: {COLOR_PRIMARY};
}}
QWidget#mqttSettingsPage QLineEdit:disabled,
QWidget#mqttSettingsPage QSpinBox:disabled,
QWidget#mqttSettingsPage QComboBox:disabled,
QWidget#mqttServerSettingsPage QLineEdit:disabled,
QWidget#mqttServerSettingsPage QSpinBox:disabled,
QWidget#mqttServerSettingsPage QComboBox:disabled,
QWidget#websocketSettingsPage QLineEdit:disabled,
QWidget#websocketSettingsPage QSpinBox:disabled {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT_MUTED};
    border-color: {COLOR_DIVIDER};
}}
QWidget#mqttSettingsPage QCheckBox,
QWidget#mqttServerSettingsPage QCheckBox,
QWidget#websocketSettingsPage QCheckBox {{
    color: {COLOR_TEXT_SECONDARY};
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QWidget#mqttSettingsPage QCheckBox:disabled,
QWidget#mqttServerSettingsPage QCheckBox:disabled,
QWidget#websocketSettingsPage QCheckBox:disabled {{
    color: {COLOR_TEXT_MUTED};
}}
"""


PRESET_PANEL_STYLE = f"""
QWidget#presetPanel {{
    background-color: {COLOR_SURFACE};
    border-left: 1px solid {COLOR_BORDER};
}}
QWidget#presetPanel QLabel {{
    color: {COLOR_TEXT_SECONDARY};
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QLabel#presetTitle {{
    color: {COLOR_TEXT};
    font-size: 14px;
    font-weight: 600;
}}
QLabel#presetHint {{
    color: {COLOR_TEXT_MUTED};
    font-size: 12px;
}}
QWidget#presetPanel QPushButton {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    padding: 3px 9px;
    min-height: 24px;
    font-family: "{FONT_UI}";
    font-size: 12px;
}}
QWidget#presetPanel QPushButton:hover {{
    background-color: {COLOR_SURFACE_HOVER};
    border-color: {COLOR_PRIMARY_BORDER};
    color: {COLOR_PRIMARY};
}}
QWidget#presetPanel QPushButton#presetRowSend {{
    background-color: {COLOR_PRIMARY};
    border-color: {COLOR_PRIMARY};
    color: #FFFFFF;
    padding: 0;
}}
QWidget#presetPanel QPushButton#presetRowSend:hover {{
    background-color: {COLOR_PRIMARY_HOVER};
    border-color: {COLOR_PRIMARY_HOVER};
}}
QWidget#presetPanel QCheckBox {{
    color: {COLOR_TEXT_SECONDARY};
    spacing: 5px;
}}
QScrollBar#presetTableScroll:horizontal {{
    background: transparent;
    height: 8px;
    margin: 0;
    border: none;
}}
QScrollBar#presetTableScroll::handle:horizontal {{
    background-color: {COLOR_BORDER_STRONG};
    min-width: 30px;
    border-radius: 4px;
}}
QScrollBar#presetTableScroll::handle:horizontal:hover {{
    background-color: {COLOR_TEXT_MUTED};
}}
QScrollBar#presetTableScroll::handle:horizontal:disabled {{
    background: transparent;
}}
QScrollBar#presetTableScroll::add-line:horizontal,
QScrollBar#presetTableScroll::sub-line:horizontal,
QScrollBar#presetTableScroll::add-page:horizontal,
QScrollBar#presetTableScroll::sub-page:horizontal {{
    background: transparent;
    border: none;
    width: 0;
    height: 0;
}}
"""
