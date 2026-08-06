Name:           operator-first-setup-cosmic
Version:        0.1.0
Release:        1%{?dist}
Summary:        COSMIC first-setup wizard for Operator Linux

%define debug_package %{nil}

License:        GPL-3.0-or-later
URL:            https://github.com/operatorlinux/first-setup

BuildRequires:  cargo
BuildRequires:  rust
BuildRequires:  gcc
BuildRequires:  cmake

Requires:       cosmic-comp
Requires:       greetd
Requires:       systemd

%description
COSMIC desktop first-setup wizard for Operator Linux.
Runs on first boot when no user accounts exist, creating the
initial user account. Includes the greeter integration glue
(greetd config, PAM service, sudoers rule).

%prep
# Building in-place with --noprep

%build
cargo build --release --locked

%install
install -Dm0755 target/release/operator-first-setup \
    %{buildroot}%{_prefix}/lib/operator/operator-first-setup
install -Dm0755 cosmic/operator-greeter-wrapper \
    %{buildroot}%{_prefix}/lib/operator/operator-greeter-wrapper

install -Dm0644 resources/app.desktop \
    %{buildroot}%{_datadir}/applications/com.operatorlinux.first-setup.desktop
install -Dm0644 resources/app.metainfo.xml \
    %{buildroot}%{_datadir}/metainfo/com.operatorlinux.first-setup.metainfo.xml
install -Dm0644 resources/icons/hicolor/scalable/apps/icon.svg \
    %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/com.operatorlinux.first-setup.svg

install -Dm0644 cosmic/sudoers.d/operator-first-setup \
    %{buildroot}%{_sysconfdir}/sudoers.d/operator-first-setup
install -Dm0755 scripts/operator-create-user \
    %{buildroot}%{_prefix}/lib/operator/operator-create-user

%files
%dir %{_prefix}/lib/operator
%{_prefix}/lib/operator/operator-first-setup
%{_prefix}/lib/operator/operator-greeter-wrapper

%{_datadir}/applications/com.operatorlinux.first-setup.desktop
%{_datadir}/metainfo/com.operatorlinux.first-setup.metainfo.xml
%{_datadir}/icons/hicolor/scalable/apps/com.operatorlinux.first-setup.svg

%{_sysconfdir}/sudoers.d/operator-first-setup
%{_prefix}/lib/operator/operator-create-user

%changelog
* Tue Jul 21 2026 operatorlinux <dev@operatorlinux.org> - 0.1.0-1
- Initial COSMIC first-setup package
