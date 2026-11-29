package `is`.xyz.mpv

import `is`.xyz.mpv.databinding.DialogPlaylistBinding
import android.content.res.ColorStateList
import android.graphics.Typeface
import android.util.Log
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.TextView
import androidx.core.content.ContextCompat
import androidx.recyclerview.widget.RecyclerView

internal class PlaylistDialog(private val player: MPVView) {
    private lateinit var binding: DialogPlaylistBinding

    private var playlist = listOf<MPVView.PlaylistItem>()
    private var selectedIndex = -1

    interface Listeners {
        fun pickFile()
        fun openUrl()
        fun onItemPicked(item: MPVView.PlaylistItem)
    }

    var listeners: Listeners? = null

    fun buildView(layoutInflater: LayoutInflater): View {
        binding = DialogPlaylistBinding.inflate(layoutInflater)
        val context = binding.root.context
        val inset = PlayerChrome.dp(context, 14)
        binding.root.setPadding(inset, inset, inset, inset)
        binding.list.clipToPadding = false
        binding.list.setPadding(0, inset, 0, inset)
        for (button in listOf(binding.shuffleBtn, binding.repeatBtn)) {
            button.minimumWidth = PlayerChrome.dp(context, 48)
            button.minimumHeight = PlayerChrome.dp(context, 48)
            button.background = PlayerChrome.ripple(context, PlayerChrome.raised, 14)
            PlayerChrome.press(button)
        }
        for (button in listOf(binding.fileBtn, binding.urlBtn)) {
            button.isAllCaps = false
            button.setTextColor(PlayerChrome.accent)
            button.background = PlayerChrome.ripple(context)
            button.visibility = if (BridgeSession.active) View.GONE else View.VISIBLE
        }

        // Set up recycler view
        binding.list.adapter = CustomAdapter(this)
        binding.list.setHasFixedSize(true)
        refresh()

        binding.fileBtn.setOnClickListener { listeners?.pickFile() }
        binding.urlBtn.setOnClickListener { listeners?.openUrl() }

        binding.shuffleBtn.setOnClickListener {
            player.changeShuffle(true)
            refresh()
        }
        binding.repeatBtn.setOnClickListener {
            player.cycleRepeat()
            refresh()
        }

        Utils.handleInsetsAsPadding(binding.root)
        return binding.root
    }

    fun refresh() {
        selectedIndex = MPVLib.getPropertyInt("playlist-pos") ?: -1
        playlist = player.loadPlaylist()
        Log.v(TAG, "PlaylistDialog: loaded ${playlist.size} items")
        binding.list.adapter!!.notifyDataSetChanged()
        binding.list.scrollToPosition(playlist.indexOfFirst { it.index == selectedIndex })

        /*
         * At least on api 33 there is in some cases a (reproducible) bug, where the space below the
         * recycler view for the two buttons is not taken into account and they go out-of-bounds of the
         * alert dialog. This fixes it.
         */
        binding.list.post {
            binding.list.parent.requestLayout()
        }

        val accent = ContextCompat.getColor(binding.root.context, R.color.accent)
        val disabled = ContextCompat.getColor(binding.root.context, R.color.alpha_disabled)
        //
        val shuffleState = player.getShuffle()
        binding.shuffleBtn.apply {
            isEnabled = playlist.size > 1
            contentDescription = "Shuffle playlist: ${if (shuffleState) "on" else "off"}"
            imageTintList = if (isEnabled)
                if (shuffleState) ColorStateList.valueOf(accent) else null
            else
                ColorStateList.valueOf(disabled)
        }
        val repeatState = player.getRepeat()
        binding.repeatBtn.apply {
            contentDescription = when (repeatState) { 1 -> "Loop playlist: on"; 2 -> "Loop current video: on"; else -> "Loop: off" }
            imageTintList = if (repeatState > 0) ColorStateList.valueOf(accent) else null
            setImageResource(if (repeatState == 2) R.drawable.ic_repeat_one_24dp else R.drawable.ic_repeat_24dp)
        }
    }

    private fun clickItem(position: Int) {
        val item = playlist[position]
        listeners?.onItemPicked(item)
    }

    class CustomAdapter(private val parent: PlaylistDialog) :
        RecyclerView.Adapter<CustomAdapter.ViewHolder>() {

        class ViewHolder(private val parent: PlaylistDialog, view: View) :
            RecyclerView.ViewHolder(view) {
            private val textView: TextView

            init {
                textView = view.findViewById(android.R.id.text1)
                view.setOnClickListener {
                    if (bindingAdapterPosition != RecyclerView.NO_POSITION) parent.clickItem(bindingAdapterPosition)
                }
                view.minimumHeight = PlayerChrome.dp(view.context, 68)
                view.background = PlayerChrome.ripple(view.context, PlayerChrome.surface, 16)
                textView.textSize = 15f
                textView.setTextColor(PlayerChrome.ink)
                textView.setPadding(PlayerChrome.dp(view.context, 18), 0, PlayerChrome.dp(view.context, 18), 0)
            }

            fun bind(item: MPVView.PlaylistItem, selected: Boolean) {
                textView.text = if (BridgeSession.active) MPVLib.getPropertyString("force-media-title")
                    ?.takeIf { it.isNotBlank() } ?: item.title ?: "Jellyfin video"
                    else item.title ?: Utils.fileBasename(item.filename)
                textView.setTypeface(null, if (selected) Typeface.BOLD else Typeface.NORMAL)
                textView.setTextColor(if (selected) PlayerChrome.accent else PlayerChrome.ink)
                itemView.background = PlayerChrome.ripple(itemView.context,
                    if (selected) 0xFF203A4D.toInt() else PlayerChrome.surface, 16)
            }
        }

        override fun onCreateViewHolder(viewGroup: ViewGroup, viewType: Int): ViewHolder {
            val view = LayoutInflater.from(viewGroup.context)
                .inflate(R.layout.dialog_playlist_item, viewGroup, false)
            return ViewHolder(parent, view)
        }

        override fun onBindViewHolder(viewHolder: ViewHolder, position: Int) {
            val item = parent.playlist[position]
            viewHolder.bind(item, item.index == parent.selectedIndex)
        }

        override fun getItemCount() = parent.playlist.size
    }

    companion object {
        private const val TAG = "mpv"
    }
}
