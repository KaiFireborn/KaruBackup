import QtQuick.Controls as Controls
import org.kde.kirigami as Kirigami

Kirigami.FormLayout {
    property alias cfg_checkoutPath: checkout.text
    property string cfg_checkoutPathDefault

    Controls.TextField {
        id: checkout
        Kirigami.FormData.label: i18n("Checkout path:")
        placeholderText: i18n("/absolute/path/to/KaruBackup")
    }
}
