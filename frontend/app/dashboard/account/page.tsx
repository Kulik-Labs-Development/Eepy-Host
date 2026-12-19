"use client";

import React, { useState, useEffect } from 'react';
import { UserCircle, Mail, Lock, Camera, CreditCard, Wallet, LogOut, ShieldAlert, X } from 'lucide-react';
import { useAuth } from '@/context/AuthContext';
import { getApiUrl } from '@/lib/api';
import { useModalPhase } from '@/src/components/Reveal';

// The literal the user must type to arm the Delete button. The backend
// re-checks the same string (case-sensitive) on POST /auth/delete-account.
const DELETE_CONFIRMATION = 'DELETE';

export default function AccountPage() {
  const { user, logout } = useAuth();
  const [profileData, setProfileData] = useState({
    fullName: '',
    email: '',
    profilePicture: null as string | null,
  });
  const [isUploading, setIsUploading] = useState(false);
  const [isSaving, setIsSaving] = useState(false);

  // Danger zone: account self-delete. The Delete button stays disabled until
  // the user has typed the literal DELETE into the confirm field.
  const [showDeleteModal, setShowDeleteModal] = useState(false);
  const [deletePassword, setDeletePassword] = useState('');
  const [deleteConfirm, setDeleteConfirm] = useState('');
  const [isDeleting, setIsDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  // Delete modal view enter/exit (300ms in / 240ms out, ANIMATION standard).
  // The isDeleting guard inside closeDeleteModal still applies - handleClose
  // just defers the parent unmount behind the exit animation.
  const { phase, handleClose } = useModalPhase();

  // Load profile data on mount
  useEffect(() => {
    async function fetchProfile() {
      try {
        const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL || 'https://api.eepy.host'}/user/profile`, {
          headers: {
            'Authorization': `Bearer ${localStorage.getItem('eepy_token')}`,
          },
        });
        if (response.ok) {
          const data = await response.json();
          setProfileData({
            fullName: data.full_name || '',
            email: data.email,
            profilePicture: data.profile_picture,
          });
        }
      } catch (error) {
        console.error("Failed to fetch profile:", error);
      }
    }
    fetchProfile();
  }, []);

  const handleImageUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;

    setIsUploading(true);
    const formData = new FormData();
    formData.append('file', file);

    try {
      const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL || 'https://api.eepy.host'}/user/avatar`, {
        method: 'POST',
        headers: {
          'Authorization': `Bearer ${localStorage.getItem('eepy_token')}`,
        },
        body: formData,
      });

      if (response.ok) {
        const data = await response.json();
        setProfileData(prev => ({ ...prev, profilePicture: data.profile_picture }));
      } else {
        alert("Failed to upload image");
      }
    } catch (error) {
      console.error("Upload error:", error);
      alert("An error occurred while uploading the image");
    } finally {
      setIsUploading(false);
    }
  };

  const openDeleteModal = () => {
    setDeletePassword('');
    setDeleteConfirm('');
    setDeleteError(null);
    setShowDeleteModal(true);
  };

  const closeDeleteModal = () => {
    if (isDeleting) return;
    setShowDeleteModal(false);
    setDeletePassword('');
    setDeleteConfirm('');
    setDeleteError(null);
  };

  const handleDeleteAccount = async () => {
    setIsDeleting(true);
    setDeleteError(null);
    try {
      // getApiUrl() (not the inline env expression the older handlers on this
      // page use): it maps any *.eepy.host to the public API host, so the
      // destructive call can never be pointed at a stale dev URL.
      const response = await fetch(`${getApiUrl()}/auth/delete-account`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${localStorage.getItem('eepy_token')}`,
        },
        body: JSON.stringify({ password: deletePassword, confirm: deleteConfirm }),
      });

      if (response.ok) {
        // Account and all of its data are gone. Clear the session through the
        // AuthContext logout path (it also drops the stored token/user), then
        // hard-navigate to the auth page — that supersedes the logout's own push
        // to '/' and guarantees no stale in-memory user state survives. The old
        // JWT is already dead server-side: there is no token blacklist, the sub
        // lookup simply fails now.
        logout();
        window.location.replace('/auth');
        return;
      }

      // 401 wrong password / 422 confirmation string / 400 superuser: show the
      // server's own detail (safe strings, no secrets by design).
      const data = await response.json().catch(() => null);
      const detail = typeof data?.detail === 'string'
        ? data.detail
        : Array.isArray(data?.detail) && typeof data.detail[0]?.msg === 'string'
          ? data.detail[0].msg
          : 'Account deletion failed.';
      setDeleteError(detail);
    } catch (error) {
      console.error('Delete account error:', error);
      setDeleteError('An error occurred while deleting the account.');
    } finally {
      setIsDeleting(false);
    }
  };

  const handleSaveChanges = async () => {
    setIsSaving(true);
    try {
      const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL || 'https://api.eepy.host'}/user/profile`, {
        method: 'PATCH',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${localStorage.getItem('eepy_token')}`,
        },
        body: JSON.stringify({ full_name: profileData.fullName }),
      });

      if (response.ok) {
        alert("Profile updated successfully!");
      } else {
        alert("Failed to save changes");
      }
    } catch (error) {
      console.error("Save error:", error);
      alert("An error occurred while saving");
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <div className="vt-main space-y-8 max-w-6xl mx-auto">
      <header className="mb-8 flex flex-col sm:flex-row sm:justify-between sm:items-center gap-4">
        <div>
          <h2 className="font-pixel font-bold text-2xl sm:text-3xl text-ink text-px-sm">Account Profile</h2>
          <p className="text-ink-dim font-body text-sm mt-1">Manage your identity and presence in the night.</p>
        </div>
        <button
          onClick={logout}
          className="btn btn-danger px-4 py-2 text-xs shrink-0 self-start sm:self-auto"
        >
          <LogOut size={16} /> Sign Out
        </button>
      </header>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-8">
        {/* Profile Sidebar */}
        <div className="panel pixel-caps p-4 sm:p-6 md:p-8 space-y-6 h-fit sm:sticky sm:top-8 [--cap:theme('colors.eepy.sage')] text-center">
          <div className="relative inline-block group">
            <div className={`well p-1.5 ${profileData.profilePicture ? 'border-eepy-sage' : ''}`}>
              {profileData.profilePicture ? (
                <img
                  src={profileData.profilePicture}
                  alt="Profile"
                  className="w-32 h-32 object-cover"
                  style={{ imageRendering: 'pixelated' }}
                />
              ) : (
                <div className="w-32 h-32 bg-night-deep flex items-center justify-center text-eepy-blush">
                  <UserCircle size={64} />
                </div>
              )}
            </div>
            <label className="btn-icon absolute -bottom-2 -right-2 cursor-pointer" title="Change avatar">
              <Camera size={16} />
              <input type="file" accept="image/*" className="hidden" onChange={handleImageUpload} disabled={isUploading} />
            </label>
            {isUploading && (
              <div className="absolute inset-0 bg-night-deep/60 flex items-center justify-center">
                <div className="w-6 h-6 border-2 border-eepy-sage border-t-transparent animate-spin" style={{ borderRadius: '2px' }} />
              </div>
            )}
          </div>
          <div className="space-y-1">
            <h3 className="font-pixel font-bold text-xl text-ink">{profileData.fullName || user?.username}</h3>
            <p className="text-ink-dim font-console text-[13px] uppercase tracking-widest">Verified Identity</p>
          </div>
          <div className="flex justify-center gap-2 flex-wrap">
            <span className="chip chip-blush">Vibe Coder</span>
            <span className="chip">Beta Tester</span>
          </div>
        </div>

        {/* Settings Content */}
        <div className="lg:col-span-2 space-y-8">
          {/* Personal Information Section */}
          <div className="panel pixel-caps p-4 sm:p-6 md:p-8 space-y-6 [--cap:theme('colors.eepy.blush')] relative overflow-hidden">
            <div className="absolute left-0 top-0 w-1.5 h-full bg-eepy-blush" />
            {/* !mt-0: the absolute stripe is child #1, so space-y-6 would otherwise
                add its margin to the first IN-FLOW child (the empty band at the
                top of the panel). */}
            <h3 className="!mt-0 font-pixel font-bold text-lg text-eepy-blush mb-4 flex items-center gap-2">
              <UserCircle size={18} /> Personal Information
            </h3>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 sm:gap-6">
              <div className="space-y-2">
                <label className="label-pixel">Full Name</label>
                <input
                  type="text"
                  placeholder="Enter your full name"
                  className="input-pixel"
                  value={profileData.fullName}
                  onChange={(e) => setProfileData({ ...profileData, fullName: e.target.value })}
                />
              </div>
              <div className="space-y-2">
                <label className="label-pixel">Email Address</label>
                <div className="relative">
                  <Mail size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim" />
                  <input readOnly value={profileData.email} className="input-pixel pl-9" />
                </div>
              </div>
            </div>
            <button
              onClick={handleSaveChanges}
              disabled={isSaving}
              className="btn btn-blush px-6 py-2.5 text-xs"
            >
              {isSaving ? 'Saving...' : 'Save Changes'}
            </button>
          </div>

          {/* Security Section */}
          <div className="panel pixel-caps p-4 sm:p-6 md:p-8 space-y-6 [--cap:theme('colors.eepy.amber')] relative overflow-hidden">
            <div className="absolute left-0 top-0 w-1.5 h-full bg-eepy-amber" />
            {/* !mt-0: stripe is child #1 — see Personal section note. */}
            <h3 className="!mt-0 font-pixel font-bold text-lg text-eepy-amber mb-4 flex items-center gap-2">
              <Lock size={18} /> Security & Access
            </h3>
            <div className="space-y-5">
              <div className="space-y-2">
                <label className="label-pixel">Current Password</label>
                <div className="relative">
                  <Lock size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim" />
                  <input type="password" placeholder="••••••••" className="input-pixel pl-9" />
                </div>
              </div>
              <div className="space-y-2">
                <label className="label-pixel">New Password</label>
                <div className="relative">
                  <Lock size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim" />
                  <input type="password" placeholder="Enter new password" className="input-pixel pl-9" />
                </div>
              </div>
              <button className="btn btn-amber px-6 py-2.5 text-xs">
                Update Password
              </button>
            </div>
          </div>

          {/* Billing & Payments Placeholder - HIDDEN until the billing leg is
              wired (12-14 00:19: display:none while it is not wired).
              Drop the `hidden` class when Payment Method / Billing History
              get real endpoints. */}
          <div className="hidden panel pixel-caps p-4 sm:p-6 md:p-8 space-y-6 [--cap:theme('colors.eepy.sage')] relative overflow-hidden">
            <div className="absolute left-0 top-0 w-1.5 h-full bg-eepy-sage" />
            {/* !mt-0: stripe is child #1 — see Personal section note. */}
            <div className="!mt-0 flex flex-col sm:flex-row sm:justify-between sm:items-center gap-2 mb-4">
              <h3 className="font-pixel font-bold text-lg text-eepy-sage flex items-center gap-2">
                <Wallet size={18} /> Billing & Subscription
              </h3>
              <span className="chip">Plan: Free Tier</span>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
              <div className="card p-4 space-y-3 group hover:border-eepy-sage/70">
                <div className="flex items-center gap-2 text-ink-faint font-console text-[15px]">
                  <CreditCard size={14} /> Payment Method
                </div>
                <p className="text-sm font-body text-ink-dim italic">No card on file.</p>
                <button className="btn btn-ghost w-full py-2 text-[11px] uppercase tracking-wider">
                  Add Payment Method
                </button>
              </div>
              <div className="card p-4 space-y-3 group hover:border-eepy-sage/70">
                <div className="flex items-center gap-2 text-ink-faint font-console text-[15px]">
                  <Wallet size={14} /> Billing History
                </div>
                <p className="text-sm font-body text-ink-dim italic">No transactions yet.</p>
                <button className="btn btn-ghost w-full py-2 text-[11px] uppercase tracking-wider">
                  View Invoices
                </button>
              </div>
            </div>
          </div>

          {/* Danger Zone */}
          <div className="panel pixel-caps p-4 sm:p-6 md:p-8 space-y-4 [--cap:theme('colors.eepy.ember')] relative overflow-hidden">
            <div className="absolute left-0 top-0 w-1.5 h-full bg-eepy-ember" />
            {/* !mt-0: stripe is child #1 — see Personal section note. */}
            <h3 className="!mt-0 font-pixel font-bold text-lg text-eepy-ember mb-4 flex items-center gap-2">
              <ShieldAlert size={18} /> Danger Zone
            </h3>
            <p className="text-sm font-body text-ink-dim">
              Deleting your account deletes every connection, tool key and stored credential. This cannot be undone.
            </p>
            <button
              onClick={openDeleteModal}
              className="btn btn-danger px-6 py-2.5 text-xs"
            >
              Delete account
            </button>
          </div>
        </div>
      </div>

      {showDeleteModal && (
        <div className={`fixed inset-0 bg-night-deep/80 flex items-end sm:items-center justify-center sm:p-4 z-[999] backdrop-blur-sm modal-veil-${phase}`}>
          <div className={`panel pixel-caps border-eepy-ember/70 p-4 sm:p-6 max-w-md w-full relative shadow-pixel-lg max-h-[92vh] overflow-y-auto [--cap:theme('colors.eepy.ember')] vt-modal-${phase}`}>
            <header className="flex items-center justify-between mb-6 pb-4 border-b-2 border-night-line gap-3">
              <h2 className="font-pixel font-bold text-base sm:text-lg flex items-center gap-2 text-ink">
                <ShieldAlert className="text-eepy-ember" size={18} shrink-0 />
                Delete account
              </h2>
              <button
                onClick={() => handleClose(closeDeleteModal)}
                disabled={isDeleting}
                className="btn-icon shrink-0"
                aria-label="Close"
              >
                <X size={16} />
              </button>
            </header>

            {/* 12-13 23:24: the deletion disclaimer - no future billing,
                billing history wiped for security. The export idea stays
                internal (future build), not promised in user-facing copy. */}
            <div className="mb-4 border-2 border-night-line bg-night-deep/40 p-3 font-console text-[12.5px] leading-relaxed text-ink-dim">
              Deleting your account stops all future billing, and all billing
              history is wiped with it for your security.
            </div>

            <div className="space-y-4">
              <div className="space-y-2">
                <label className="label-pixel" htmlFor="delete-account-password">Password</label>
                <input
                  id="delete-account-password"
                  type="password"
                  autoComplete="current-password"
                  placeholder="••••••••"
                  className="input-pixel"
                  value={deletePassword}
                  onChange={(e) => setDeletePassword(e.target.value)}
                  disabled={isDeleting}
                />
              </div>

              <div className="space-y-2">
                <label className="label-pixel" htmlFor="delete-account-confirm">Type DELETE to confirm</label>
                <input
                  id="delete-account-confirm"
                  type="text"
                  autoComplete="off"
                  placeholder="DELETE"
                  className="input-pixel"
                  value={deleteConfirm}
                  onChange={(e) => setDeleteConfirm(e.target.value)}
                  disabled={isDeleting}
                />
              </div>

              {deleteError && (
                <p className="text-sm mt-3 p-2.5 font-body border-l-4 text-eepy-ember border-eepy-ember bg-eepy-ember/5">
                  {deleteError}
                </p>
              )}

              <div className="flex flex-col sm:flex-row gap-3 pt-2">
                <button
                  onClick={() => handleClose(closeDeleteModal)}
                  disabled={isDeleting}
                  className="btn btn-ghost flex-1 py-2.5 text-xs"
                >
                  Cancel
                </button>
                <button
                  onClick={handleDeleteAccount}
                  disabled={isDeleting || deleteConfirm !== DELETE_CONFIRMATION}
                  className="btn btn-danger flex-1 py-2.5 text-xs"
                >
                  {isDeleting ? 'Deleting...' : 'Delete account'}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
